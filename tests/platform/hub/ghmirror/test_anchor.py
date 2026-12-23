"""The pull reader's reconciliation as the anchor of the mirror, in comparison only (ADR-2032 S7, first slice;
`agent_hub.ghmirror.anchor`), on a real PostgreSQL: every cause, the settling time before a difference counts, the
pull requests GitHub no longer lists, the pause during a rebuild of the mirror, and the reader that hands each answered
page over only while both switches are on and goes on when the comparison fails.

The repositories, accounts and pull requests are invented."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_core.record.connection import parse_connection_string
from agent_doubles.github import webhooks as gh
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import open_pool
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_READER, Switches
from agent_hub.ghmirror import anchor
from agent_hub.ghmirror.anchor import Stored
from agent_hub.pulls import core_repos, store
from agent_hub.pulls.graphql import Listed
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.support import HEAD, Connection, Sent, deliver, double, pull
from tests.platform.hub.pulls import test_pull_reader as reading

ORG = UUID("01a2a000-0000-7000-8000-0000000000e0")
NOW = FIXED_NOW
NAME = "invented-org/mirror"


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def later(seconds: float) -> datetime:
    return NOW + timedelta(seconds=seconds)


def listed(number: int, updated: int = 2000, **change: Any) -> Listed:
    """GitHub's listed pull request as the reconciliation parses it, equal to the mirror's `support.pull` by default."""
    values: dict[str, Any] = {
        "number": number,
        "updated_at": at(updated),
        "head_sha": HEAD.upper(),
        "mergeable": "MERGEABLE",
        "rollup": "SUCCESS",
        "comments": 0,
        "draft": False,
        "base": "develop",
        "head": "feature",
        "labels": ("ci",),
    }
    values.update(change)
    return Listed(**values)


def core_repo(owner: Connection, name: str, offset: int) -> UUID:
    repo = UUID(uuid7(int(NOW.timestamp() * 1000) + offset))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, now())", (repo, ORG, name)
    )
    return repo


def results(writer: Connection, repo: UUID) -> dict[int, tuple[str, list[str], bool]]:
    rows = writer.execute("SELECT number, cause, fields, counted FROM hub.gh_anchor WHERE repo_id = %s", (repo,))
    return {int(row[0]): (str(row[1]), list(row[2]), bool(row[3])) for row in rows.fetchall()}


def day_counts(writer: Connection) -> dict[str, int]:
    rows = writer.execute("SELECT cause, count FROM hub.gh_anchor_count WHERE day = %s", (NOW.date(),)).fetchall()
    return {str(cause): int(count) for cause, count in rows}


def page(
    writer: Connection, repo: UUID, pulls: list[Listed], now: datetime, *, last: bool = True, name: str = NAME
) -> anchor.Result:
    with writer.transaction():
        return anchor.compare_page(writer, repo, name, pulls, {item.number for item in pulls}, last, now)


# ------------------------------------------------------------------------------------------------- the settling time


def test_a_difference_counts_only_once_it_lasted_the_settling_time() -> None:
    """`step`: the first sight of a difference keeps it uncounted; it counts once, when it has lasted SETTLE_SECONDS;
    one that ends before counts one `delivery_late`, an explained one nothing; a counted one that ends counts nothing
    more; another cause of a counted difference settles anew."""
    settle = anchor.SETTLE_SECONDS
    first, kept = anchor.step(None, "delivery_missing", ("draft",), NOW)
    assert (first, kept) == (Stored("delivery_missing", ("draft",), NOW, False), ())
    assert first is not None
    assert anchor.step(first, "delivery_missing", ("draft",), later(settle - 1)) == (None, ())
    widened, _ = anchor.step(first, "delivery_missing", ("draft", "labels"), later(10))
    assert widened == Stored("delivery_missing", ("draft", "labels"), NOW, False)  # the same difference goes on
    counted, found = anchor.step(first, "delivery_missing", ("draft",), later(settle))
    assert (counted, found) == (Stored("delivery_missing", ("draft",), NOW, True), ("delivery_missing",))
    assert counted is not None
    assert anchor.step(counted, "delivery_missing", ("draft",), later(settle * 5)) == (None, ())
    assert anchor.step(counted, "equal", (), later(settle * 5)) == (Stored("equal", (), later(settle * 5), False), ())
    again, _ = anchor.step(counted, "projection", ("draft",), later(settle * 5))
    assert again == Stored("projection", ("draft",), later(settle * 5), False)
    # a difference that ends inside the settling time was a late delivery, an explained one nothing
    assert anchor.step(first, "equal", (), later(60)) == (Stored("equal", (), later(60), False), ("delivery_late",))
    unprojected = Stored("not_projected", (), NOW, False)
    assert anchor.step(unprojected, "equal", (), later(60)) == (Stored("equal", (), later(60), False), ())
    # from an explained cause to a defect the settling time starts again
    assert anchor.step(unprojected, "delivery_missing", ("draft",), later(settle)) == (
        Stored("delivery_missing", ("draft",), later(settle), False),
        (),
    )
    equal = Stored("equal", (), NOW, False)
    assert anchor.step(equal, "equal", (), later(settle)) == (None, ())
    assert anchor.step(None, "equal", (), NOW) == (equal, ())


# ------------------------------------------------------------------------------------------------------- the database


def test_each_cause_is_kept_and_counted_once_it_settled(writer: Connection, owner: Connection) -> None:
    repo = double()
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(repo, pull(number), "opened", 2000))
            for number in (12, 14, 15, 16, 17, 18, 19)
        ]
        + [
            Sent("issue_comment", gh.issue_comment(repo, 12, "created", 2100, comment=41, body="Looks fine.")),
            Sent("pull_request", gh.pull_request(repo, pull(19, state="closed", closed=2500), "closed", 2500)),
        ],
        NOW,
    )
    hooked, unhooked = core_repo(owner, NAME, 1), core_repo(owner, "invented-org/unhooked", 2)
    github = [
        listed(12, 2100, comments=1),  # equal, its one comment included
        listed(13),  # no delivery of it since the hook
        listed(14, 3000, draft=True),  # the mirror is older: a delivery is missing
        listed(15, labels=("ci", "new")),  # the same time: the projection differs
        listed(16, 1500, base="main"),  # the mirror is newer and still differs
        listed(17, comments=2),  # seen opened, and two comments the mirror lacks
        listed(1017, draft=None, base=None, head=None, labels=None),  # unknown to the mirror, fields GitHub lacked
    ]
    # 18 is open in the mirror but no longer listed; 19 is closed in both
    assert page(writer, hooked, github, NOW) == anchor.Result(8, ())
    assert page(writer, unhooked, [listed(1)], NOW, name="invented-org/unhooked") == anchor.Result(1, ())
    expected = {
        12: ("equal", [], False),
        13: ("not_projected", [], False),
        14: ("delivery_missing", ["draft"], False),
        15: ("projection", ["labels"], False),
        16: ("unexplained", ["base"], False),
        17: ("delivery_missing", ["comments"], False),
        18: ("delivery_missing", ["state"], False),
        1017: ("not_projected", [], False),
    }
    assert results(writer, hooked) == expected
    assert results(writer, unhooked) == {1: ("repository_unknown", [], False)}
    assert day_counts(writer) == {"compared": 9}
    # within the settling time nothing is written and nothing counted but the comparison
    changed = writer.execute("SELECT max(changed_at) FROM hub.gh_anchor").fetchone()
    assert page(writer, hooked, github, later(60)) == anchor.Result(8, ())
    assert writer.execute("SELECT max(changed_at) FROM hub.gh_anchor").fetchone() == changed
    # once settled, each difference counts once
    settled = page(writer, hooked, github, later(anchor.SETTLE_SECONDS))
    assert sorted(settled.counted) == sorted(
        ["not_projected", "not_projected", "delivery_missing", "delivery_missing", "delivery_missing", "projection"]
        + ["unexplained"]
    )
    assert {number: row[2] for number, row in results(writer, hooked).items()} == {
        number: number != 12 for number in expected
    }
    page(writer, hooked, github, later(anchor.SETTLE_SECONDS + 60))
    assert day_counts(writer) == {
        "compared": 9 + 8 * 3,
        "not_projected": 2,
        "delivery_missing": 3,
        "projection": 1,
        "unexplained": 1,
    }
    # the missing delivery arrives: the counted difference ends without another count; 18 is closed now and leaves
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(repo, pull(14, draft=True), "converted_to_draft", 3000)),
            Sent("pull_request", gh.pull_request(repo, pull(18, state="closed", closed=3000), "closed", 3000)),
        ],
        NOW,
    )
    page(writer, hooked, github, later(400))
    found = results(writer, hooked)
    assert (found[14], found[18]) == (("equal", [], False), ("equal", [], False))
    assert day_counts(writer)["delivery_missing"] == 3
    # a difference that ends inside the settling time counts one late delivery and no difference
    newer = [listed(12, 4000, comments=1, labels=("ci", "wip")), *github[1:]]
    page(writer, hooked, newer, later(500))
    assert results(writer, hooked)[12] == ("delivery_missing", ["labels"], False)
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(12, labels=["ci", "wip"]), "labeled", 4000))], NOW)
    page(writer, hooked, newer, later(560))
    assert results(writer, hooked)[12] == ("equal", [], False)
    assert (day_counts(writer)["delivery_late"], day_counts(writer)["delivery_missing"]) == (1, 3)


def test_only_the_last_page_compares_what_github_no_longer_lists(writer: Connection, owner: Connection) -> None:
    repo = double()
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(21), "opened", 2000))], NOW)
    hooked = core_repo(owner, NAME, 3)
    assert page(writer, hooked, [listed(20)], NOW, last=False) == anchor.Result(1, ())
    assert set(results(writer, hooked)) == {20}
    assert page(writer, hooked, [], NOW, last=False) == anchor.Result(0, ())
    assert page(writer, hooked, [listed(20)], NOW) == anchor.Result(2, ())
    assert results(writer, hooked)[21] == ("delivery_missing", ["state"], False)
    # GitHub lists it again: the difference ends; the next last page no longer names it
    assert page(writer, hooked, [listed(20), listed(21)], later(30)).compared == 2
    assert page(writer, hooked, [listed(20), listed(21)], later(60)).compared == 2


def test_no_page_is_compared_while_the_mirror_is_rebuilt(writer: Connection, owner: Connection) -> None:
    hooked = core_repo(owner, NAME, 4)
    writer.execute("UPDATE hub.gh_position SET rebuild_requested_at = %s WHERE name = 'projector'", (NOW,))
    assert page(writer, hooked, [listed(12)], NOW) == anchor.Result(0, ())
    assert results(writer, hooked) == {}
    assert day_counts(writer) == {}


# --------------------------------------------------------------------------------------------------------- the reader


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def scene(
    writer: Connection, pool: Any, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> Iterator[reading.Scene]:
    """The reader of `test_pull_reader` with its invented repositories, the counts of this test alone."""
    monkeypatch.setattr(core_repos, "load", lambda path=core_repos.PATH: (reading.CORE, reading.DOCS, reading.ALIAS))
    monkeypatch.setattr(store, "review2_model", lambda repo, base: None)
    monkeypatch.setattr(anchor, "COUNTS", anchor.Counts())
    previous = set_publisher(MemoryPublisher())
    try:
        yield reading.Scene(writer, pool, key, reading.world())
    finally:
        set_publisher(previous)


ON = Switches("local", frozenset({GITHUB_MIRROR, GITHUB_MIRROR_READER}))


def test_the_reader_hands_each_answered_page_over_only_while_both_switches_are_on(scene: reading.Scene) -> None:
    """Off (the reader's tests run so), no row of the anchor is written and no line shown; with `github_mirror_reader`
    alone neither; with both, each listed pull request of the answered page is compared."""
    scene.run()
    assert scene.writer.execute("SELECT count(*) FROM hub.gh_anchor").fetchone() == (0,)
    assert anchor.COUNTS.lines() == []
    scene.context.config.features = Switches("local", frozenset({GITHUB_MIRROR_READER}))
    scene.run(60)
    assert scene.writer.execute("SELECT count(*) FROM hub.gh_anchor").fetchone() == (0,)
    scene.context.config.features = ON
    scene.run(60)
    repo = scene.repo()
    # the mirror holds no repository of the double: every listed pull request is `repository_unknown`
    assert results(scene.writer, repo.id) == {number: ("repository_unknown", [], False) for number in (11, 12, 13)}
    assert 'agent_hub_github_anchor_total{cause="compared"} 3' in anchor.COUNTS.lines()
    assert "agent_hub_github_anchor_failures_total 0" in anchor.COUNTS.lines()


def test_a_failed_comparison_never_ends_the_reader_s_pass(
    scene: reading.Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> anchor.Result:
        raise RuntimeError("invented failure")

    monkeypatch.setattr(anchor, "compare_page", broken)
    scene.context.config.features = ON
    scene.run()
    assert scene.pull(11, "state") == ("open",)  # the reader read and wrote as without the comparison
    assert "agent_hub_github_anchor_failures_total 1" in anchor.COUNTS.lines()
