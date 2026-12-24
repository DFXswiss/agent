"""The mirror in comparison with the pull reader's tables (ADR-2032 section 3.7, `agent_hub.ghmirror.compare`), on a
real PostgreSQL: every cause of a difference, each counted once per change, and the walk in pages that starts again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.crypto.ids import uuid7
from agent_hub.features import GITHUB_MIRROR, Switches
from agent_hub.ghmirror import compare, jobs, projector
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghmirror.support import (
    HEAD,
    Connection,
    Sent,
    counts,
    deliver,
    double,
    one,
    pull,
    retotal,
    review_text,
)

ORG = UUID("01a2a000-0000-7000-8000-0000000000c0")
NOW = FIXED_NOW
SECOND = review_text("second-no-defect.txt")
FIRST = review_text("first-no-defect.txt")
REVIEW_HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
MODEL = "01a27476-3fa3-7a69-99dc-a9f86364b961"


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def new_id(offset: int = 0) -> UUID:
    return UUID(uuid7(int((NOW + timedelta(milliseconds=offset)).timestamp() * 1000)))


def core_repo(owner: Connection, name: str) -> UUID:
    repo = new_id()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, now())", (repo, ORG, name)
    )
    return repo


def core_pull(owner: Connection, repo: UUID, number: int, updated: int, **change: Any) -> UUID:
    values: dict[str, Any] = {
        "draft": False,
        "labels": ["ci"],
        "state": "open",
        "base": "develop",
        "head": "feature",
        "head_sha": HEAD,
        "author": "dev-one",
    }
    values.update(change)
    pull_id = new_id(number)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, 'Invented', %s, %s, %s, %s, %s, %s, %s, %s, %s, 'waiting', true, false, false, now(),"
        " 'reconcile')",
        (
            pull_id,
            ORG,
            repo,
            number,
            values["author"],
            values["draft"],
            values["labels"],
            values["state"],
            values["base"],
            values["head"],
            values["head_sha"],
            at(1000),
            at(updated),
        ),
    )
    return pull_id


def core_review(owner: Connection, repo: UUID, comment: int, **change: Any) -> UUID:
    values: dict[str, Any] = {
        "run": 2,
        "head_sha": REVIEW_HEAD,
        "result": "no_defect",
        "defects": 0,
        "model": MODEL,
        "blocks_merge": False,
        "author": "reviewer",
    }
    values.update(change)
    review = new_id(comment)
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, model,"
        " model_read, blocks_merge, author, at, read_at) VALUES (%s, %s, %s, 12, %s, %s, %s, %s, %s, %s, true, %s, %s,"
        " %s, now())",
        (
            review,
            ORG,
            repo,
            comment,
            values["run"],
            values["head_sha"],
            values["result"],
            values["defects"],
            values["model"],
            values["blocks_merge"],
            values["author"],
            at(3500),
        ),
    )
    return review


def causes(writer: Connection) -> dict[UUID, tuple[str, list[str]]]:
    rows = writer.execute("SELECT id, cause, fields FROM hub.gh_compare").fetchall()
    return {UUID(str(row[0])): (str(row[1]), list(row[2])) for row in rows}


def walk(writer: Connection, subject: str, page: int = compare.PAGE) -> int:
    with writer.transaction():
        return compare.compare_page(writer, subject, NOW, page)


def test_each_pull_request_and_review_gets_its_cause_and_each_difference_counts_once(
    writer: Connection, owner: Connection
) -> None:
    repo = double()
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(repo, pull(12), "opened", 2000)),
            Sent("pull_request", gh.pull_request(repo, pull(14, draft=True), "opened", 2000)),
            Sent("pull_request", gh.pull_request(repo, pull(15, labels=["ci", "new"]), "labeled", 2000)),
            Sent("pull_request", gh.pull_request(repo, pull(16, user="someone"), "opened", 2000)),
            Sent(
                "pull_request",
                gh.pull_request(repo, pull(17, state="merged", merged_at=2000, closed=2000), "closed", 2000),
            ),
            Sent(
                "issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=SECOND, user="reviewer")
            ),
            Sent(
                "issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=44, body=SECOND, user="reviewer")
            ),
            Sent(
                "issue_comment", gh.issue_comment(repo, 12, "deleted", 3600, comment=44, body=SECOND, user="reviewer")
            ),
            Sent("issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=45, body=FIRST)),
        ],
        NOW,
    )
    hooked, unhooked = core_repo(owner, "invented-org/mirror"), core_repo(owner, "invented-org/unhooked")
    pulls = {
        "equal": core_pull(owner, hooked, 12, 2000),
        "not_projected": core_pull(owner, hooked, 13, 2000),
        "mirror_behind": core_pull(owner, hooked, 14, 3000),
        "core_behind": core_pull(owner, hooked, 15, 1500),
        "projection": core_pull(owner, hooked, 16, 2000),
        "merged": core_pull(owner, hooked, 17, 2000, state="merged"),
        "repository_unknown": core_pull(owner, unhooked, 1, 2000),
    }
    reviews = {
        "equal": core_review(owner, hooked, 41),
        "not_projected": core_review(owner, hooked, 43),
        "ended": core_review(owner, hooked, 44),
        "projection": core_review(owner, hooked, 45, author="ghost"),
    }
    assert walk(writer, "pull") == 7
    assert walk(writer, "review") == 4
    found = causes(writer)
    assert {name: found[key] for name, key in pulls.items()} == {
        "equal": ("equal", []),
        "not_projected": ("not_projected", []),
        "mirror_behind": ("mirror_behind", ["draft"]),
        "core_behind": ("core_behind", ["labels"]),
        "projection": ("projection", ["author"]),
        "merged": ("equal", []),
        "repository_unknown": ("repository_unknown", []),
    }
    assert {name: found[key] for name, key in reviews.items()} == {
        "equal": ("equal", []),
        "not_projected": ("not_projected", []),
        "ended": ("ended", []),
        "projection": ("projection", ["run", "model", "blocks_merge", "author"]),
    }
    expected = {
        ("pull", "not_projected"): 1,
        ("pull", "mirror_behind"): 1,
        ("pull", "core_behind"): 1,
        ("pull", "projection"): 1,
        ("pull", "repository_unknown"): 1,
        ("review", "not_projected"): 1,
        ("review", "ended"): 1,
        ("review", "projection"): 1,
    }
    assert {key: value for key, value in counts(writer).items() if key[0] in ("pull", "review")} == expected
    # the next walk finds the same: nothing is written or counted again
    since = one(writer, "SELECT since FROM hub.gh_compare WHERE id = %s", pulls["mirror_behind"])
    assert (walk(writer, "pull"), walk(writer, "review")) == (7, 4)
    assert {key: value for key, value in counts(writer).items() if key[0] in ("pull", "review")} == expected
    assert one(writer, "SELECT since FROM hub.gh_compare WHERE id = %s", pulls["mirror_behind"]) == since
    # the reader catches up: the difference ends without a count; a new one counts once more
    owner.execute("UPDATE hub.core_pull SET draft = true WHERE id = %s", (pulls["mirror_behind"],))
    owner.execute("UPDATE hub.core_pull SET labels = '{}' WHERE id = %s", (pulls["equal"],))
    walk(writer, "pull")
    found = causes(writer)
    assert (found[pulls["mirror_behind"]], found[pulls["equal"]]) == (("equal", []), ("projection", ["labels"]))
    assert counts(writer)[("pull", "projection")] == 2


CORE = {
    "state": "open",
    "draft": False,
    "head_sha": HEAD,
    "head": "feature",
    "base": "develop",
    "labels": ["a", "b"],
    "author": "dev-one",
}
MIRROR = {
    "state": "open",
    "merged": False,
    "draft": False,
    "head_sha": HEAD,
    "head_ref": "feature",
    "base_ref": "develop",
    "labels": ["b", "a"],
    "author_login": "dev-one",
}


def pull_row(
    core: dict[str, Any], mirror: dict[str, Any], *, core_at: int = 2000, mirror_at: int = 2000
) -> tuple[Any, ...]:
    """A row of `compare.PULLS`: the reader's side, then the mirror's."""
    theirs = {**CORE, **core}
    ours = {**MIRROR, **mirror}
    return (
        new_id(),
        theirs["state"],
        theirs["draft"],
        theirs["head_sha"],
        theirs["head"],
        theirs["base"],
        theirs["labels"],
        theirs["author"],
        at(core_at),
        True,
        ours["state"],
        ours["merged"],
        ours["draft"],
        ours["head_sha"],
        ours["head_ref"],
        ours["base_ref"],
        ours["labels"],
        ours["author_login"],
        at(mirror_at),
        True,
        ours.get("tie", False),
    )


@pytest.mark.parametrize(
    ("core", "mirror", "fields"),
    [
        ({}, {}, ()),
        ({"head_sha": "b" * 40}, {}, ("head_sha",)),
        ({}, {"head_sha": "b" * 40}, ("head_sha",)),
        ({"head": "other"}, {}, ("head",)),
        ({}, {"head_ref": "other"}, ("head",)),
        ({"base": "main"}, {}, ("base",)),
        ({}, {"base_ref": "main"}, ("base",)),
        ({"draft": True}, {}, ("draft",)),
        ({"state": "closed"}, {}, ("state",)),
        ({"state": "merged"}, {"state": "closed", "merged": True}, ()),
        ({"state": "closed"}, {"state": "closed", "merged": True}, ("state",)),
        ({"labels": ["b", "a", "c"]}, {}, ("labels",)),
        ({"author": "ghost"}, {"author_login": None}, ()),
        ({"author": "dev-one"}, {"author_login": None}, ("author",)),
        ({"author": "someone"}, {}, ("author",)),
        ({"draft": True, "head": "x", "author": "y"}, {}, ("draft", "head", "author")),
    ],
)
def test_each_field_of_a_pull_request_is_compared_with_the_reader_s_side(
    core: dict[str, Any], mirror: dict[str, Any], fields: tuple[str, ...]
) -> None:
    cause, found = compare.pull_cause(pull_row(core, mirror))
    assert found == fields
    assert cause == ("projection" if fields else "equal")


def test_the_cause_of_a_pull_request_s_difference_follows_the_times_and_the_tie() -> None:
    differs = {"draft": True}
    assert compare.pull_cause(pull_row(differs, {}, core_at=2001)) == ("mirror_behind", ("draft",))
    assert compare.pull_cause(pull_row(differs, {}, mirror_at=2001)) == ("core_behind", ("draft",))
    assert compare.pull_cause(pull_row(differs, {"tie": True}, core_at=2001)) == ("tie", ("draft",))
    assert compare.pull_cause(pull_row({}, {"tie": True})) == ("equal", ())
    row = list(pull_row({}, {}))
    row[9] = None
    assert compare.pull_cause(row) == ("not_projected", ())
    row[19] = False
    assert compare.pull_cause(row) == ("repository_unknown", ())


def review_row(
    core: dict[str, Any], mirror: dict[str, Any] | None, *, ended: bool = False, tie: bool = False
) -> tuple[Any, ...]:
    """A row of `compare.REVIEWS`: the reader's side, then the mirror's record (None for none)."""
    values = (2, REVIEW_HEAD, "no_defect", 0, MODEL, False, "reviewer")
    names = ("run", "head_sha", "result", "defects", "model", "blocks_merge", "author")
    theirs = tuple(core.get(name, value) for name, value in zip(names, values, strict=True))
    if mirror is None:
        return (new_id(), *theirs, *([None] * 9), False)
    ours = tuple(mirror.get(name, value) for name, value in zip(names, values, strict=True))
    return (new_id(), *theirs, 41, *ours, ended, tie)


@pytest.mark.parametrize("name", ["run", "head_sha", "result", "defects", "model", "blocks_merge", "author"])
def test_each_field_of_a_review_record_is_compared(name: str) -> None:
    other: dict[str, Any] = {
        "run": 1,
        "head_sha": "b" * 40,
        "result": "defects",
        "defects": 2,
        "model": "another",
        "blocks_merge": True,
        "author": "someone",
    }
    assert compare.review_cause(review_row({name: other[name]}, {})) == ("projection", (name,))
    assert compare.review_cause(review_row({}, {name: other[name]})) == ("projection", (name,))


def test_the_cause_of_a_review_record() -> None:
    assert compare.review_cause(review_row({}, {})) == ("equal", ())
    assert compare.review_cause(review_row({"author": "ghost"}, {"author": None})) == ("equal", ())
    assert compare.review_cause(review_row({}, {"author": None})) == ("projection", ("author",))
    assert compare.review_cause(review_row({}, None)) == ("not_projected", ())
    assert compare.review_cause(review_row({}, {}, ended=True)) == ("ended", ())
    assert compare.review_cause(review_row({"run": 1}, {}, ended=True, tie=True)) == ("ended", ("run",))
    assert compare.review_cause(review_row({"run": 1}, {}, tie=True)) == ("tie", ("run",))
    assert compare.review_cause(review_row({}, {}, tie=True)) == ("equal", ())


def test_with_records_deciding_a_coordinated_repository_s_review_records_are_skipped(
    writer: Connection, owner: Connection
) -> None:
    """While `records_decide` is on, a review row of a listed and coordinated repository is neither judged nor
    counted, the walk still moves past it, and its old result stays; any other row is judged as before."""
    coordinated, other = core_repo(owner, "invented-org/mirror"), core_repo(owner, "invented-org/other")
    owner.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", (other,))
    old = core_review(owner, coordinated, 41)
    assert walk(writer, "review") == 1
    assert causes(writer)[old] == ("not_projected", [])
    skipped, judged = core_review(owner, coordinated, 43), core_review(owner, other, 44)
    before = counts(writer)
    with writer.transaction():
        assert compare.compare_page(writer, "review", NOW, records=True) == 3
    found = causes(writer)
    assert skipped not in found
    assert found[old] == ("not_projected", [])
    assert found[judged] == ("not_projected", [])
    assert counts(writer)[("review", "not_projected")] == before[("review", "not_projected")] + 1
    owner.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", (coordinated,))
    with writer.transaction():
        assert compare.compare_page(writer, "review", NOW, records=True) == 3
    assert causes(writer)[skipped] == ("not_projected", [])


def test_a_short_page_of_skipped_rows_moves_the_walk_to_its_start(writer: Connection, owner: Connection) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    ids = sorted(core_review(owner, hooked, comment) for comment in (41, 42, 43))
    with writer.transaction():
        assert compare.compare_page(writer, "review", NOW, 2, records=True) == 2
    assert one(writer, "SELECT after_id FROM hub.gh_position WHERE name = 'compare_review'")[0] == ids[1]
    with writer.transaction():
        assert compare.compare_page(writer, "review", NOW, 2, records=True) == 1
    assert one(writer, "SELECT after_id FROM hub.gh_position WHERE name = 'compare_review'")[0] is None
    assert causes(writer) == {}
    assert counts(writer) == {}


def test_changed_fields_under_the_same_cause_are_written_and_not_counted_again(
    writer: Connection, owner: Connection
) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 2000))], NOW)
    hooked = core_repo(owner, "invented-org/mirror")
    behind = core_pull(owner, hooked, 12, 3000, draft=True)
    walk(writer, "pull")
    assert causes(writer)[behind] == ("mirror_behind", ["draft"])
    owner.execute("UPDATE hub.core_pull SET labels = '{other}' WHERE id = %s", (behind,))
    later = NOW + timedelta(minutes=1)
    with writer.transaction():
        compare.compare_page(writer, "pull", later)
    assert causes(writer)[behind] == ("mirror_behind", ["draft", "labels"])
    assert one(writer, "SELECT since FROM hub.gh_compare WHERE id = %s", behind) == (later,)
    assert counts(writer)[("pull", "mirror_behind")] == 1
    owner.execute("UPDATE hub.core_pull SET draft = false, labels = '{ci}' WHERE id = %s", (behind,))
    walk(writer, "pull")
    owner.execute("UPDATE hub.core_pull SET draft = true WHERE id = %s", (behind,))
    walk(writer, "pull")
    assert counts(writer)[("pull", "mirror_behind")] == 2  # equal in between: the new difference counts again


def test_the_walk_takes_each_row_once_in_the_order_of_its_id(writer: Connection, owner: Connection) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    ids = sorted(core_pull(owner, hooked, number, 2000) for number in (5, 3, 1, 4, 2))
    seen: list[UUID] = []
    for _ in range(3):
        before = set(causes(writer))
        walk(writer, "pull", page=2)
        seen.extend(sorted(set(causes(writer)) - before))
        position = one(writer, "SELECT after_id FROM hub.gh_position WHERE name = 'compare_pull'")[0]
        assert position in (None, ids[len(seen) - 1])
    assert seen == ids


def test_of_two_repositories_of_one_name_the_newer_is_compared(writer: Connection, owner: Connection) -> None:
    """A repository deleted and created again under the same name has a new ID: the mirror's newest of the name."""
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 2000))], NOW)
    again = Repo("Invented-Org", "Mirror", 9, 70, "Organization", False, "main", None, 0)
    payload = gh.event_payload("repository", again, "created")
    payload["repository"]["updated_at"] = "2026-01-01T00:00:00Z"
    deliver(writer, [Sent("repository", payload)], NOW)
    hooked = core_repo(owner, "invented-org/mirror")
    found = core_pull(owner, hooked, 12, 2000)
    assert walk(writer, "pull") == 1
    assert causes(writer)[found] == ("not_projected", [])


def test_only_an_open_tie_reads_as_a_tie(writer: Connection, owner: Connection) -> None:
    repo = double()
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(repo, pull(12), "opened", 2000)),
            Sent(
                "issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=SECOND, user="reviewer")
            ),
        ],
        NOW,
    )
    writer.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, detail, seq, opened_at,"
        " closed_at, closed_seq) VALUES (gen_random_uuid(), 'pull', 1212, 7, 'invented-org', 'tie', NULL, 1, now(),"
        " now(), 2), (gen_random_uuid(), 'comment', 41, 7, 'invented-org', 'tie', NULL, 1, now(), now(), 2),"
        " (gen_random_uuid(), 'pull', 1212, 7, 'invented-org', 'future', 'as_of', 1, now(), NULL, NULL),"
        " (gen_random_uuid(), 'comment', 41, 7, 'invented-org', 'future', 'as_of', 1, now(), NULL, NULL)"
    )
    retotal(writer)  # the reasons seeded directly: their totals as OPEN and CLOSE would have moved them
    hooked = core_repo(owner, "invented-org/mirror")
    differs = core_pull(owner, hooked, 12, 2000, labels=["other"])
    review = core_review(owner, hooked, 41, model="another-model")
    walk(writer, "pull")
    walk(writer, "review")
    found = causes(writer)
    assert found[differs] == ("projection", ["labels"])
    assert found[review] == ("projection", ["model"])


def test_a_known_tie_is_its_own_cause(writer: Connection, owner: Connection) -> None:
    repo = double()
    tied = [
        Sent("pull_request", gh.pull_request(repo, pull(12, labels=["a"]), "labeled", 2000)),
        Sent("pull_request", gh.pull_request(repo, pull(12, labels=["b"]), "labeled", 2000)),
        Sent("issue_comment", gh.issue_comment(repo, 12, "edited", 3600, comment=41, body=SECOND, user="reviewer")),
        Sent("issue_comment", gh.issue_comment(repo, 12, "edited", 3600, comment=41, body=FIRST, user="reviewer")),
    ]
    deliver(writer, tied, NOW)
    kept = one(writer, "SELECT labels FROM hub.gh_pull")[0]
    review = one(writer, "SELECT run FROM hub.gh_a38_review")[0]
    hooked = core_repo(owner, "invented-org/mirror")
    differs = core_pull(owner, hooked, 12, 2000, labels=["c"])
    other = core_review(owner, hooked, 41, run=3 - review)
    assert (walk(writer, "pull"), walk(writer, "review")) == (1, 1)
    found = causes(writer)
    assert found[differs] == ("tie", ["labels"])
    assert found[other][0] == "tie"
    owner.execute("UPDATE hub.core_pull SET labels = %s WHERE id = %s", (kept, differs))
    walk(writer, "pull")
    assert causes(writer)[differs] == ("equal", [])
    assert {key: value for key, value in counts(writer).items() if key[0] in ("pull", "review")} == {
        ("pull", "tie"): 1,
        ("review", "tie"): 1,
    }


def test_a_second_comparison_never_waits_and_counts_nothing(
    migrated_db: Any, writer: Connection, owner: Connection
) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    core_pull(owner, hooked, 13, 2000)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        assert other.execute(compare.LOCK).fetchone() == (True,)
        assert walk(writer, "pull") == 0
    assert causes(writer) == {}
    assert counts(writer) == {}
    assert one(writer, "SELECT after_id, moved_at FROM hub.gh_position WHERE name = 'compare_pull'") == (None, None)
    assert walk(writer, "pull") == 1
    assert counts(writer) == {("pull", "repository_unknown"): 1}


def test_the_walk_goes_in_pages_and_starts_again(writer: Connection, owner: Connection) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    for number in range(1, 6):
        core_pull(owner, hooked, number, 2000)
    assert [walk(writer, "pull", page=2) for _ in range(4)] == [2, 2, 1, 2]
    assert one(writer, "SELECT after_id FROM hub.gh_position WHERE name = 'compare_pull'")[0] is not None
    assert len(causes(writer)) == 5


def test_an_empty_table_is_a_short_page(writer: Connection) -> None:
    assert (walk(writer, "pull"), walk(writer, "review")) == (0, 0)
    assert causes(writer) == {}


def test_a_pass_stops_after_its_pages(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    for number in range(1, 6):
        core_pull(owner, hooked, number, 2000)
    monkeypatch.setattr(compare, "PAGE", 2)
    features = Switches("local", frozenset({GITHUB_MIRROR}))
    context = SimpleNamespace(pool=hub_pool, clock=FixedClock(NOW), config=SimpleNamespace(features=features))
    assert compare.run(context, pages=2) == 4  # two full pages of pull requests, then the reviews' short one
    assert len(causes(writer)) == 4


def test_the_jobs_are_the_projector_and_the_comparison() -> None:
    assert [(job.name, job.interval_seconds) for job in jobs.JOBS] == [
        ("ghmirror.project", projector.PASS_SECONDS),
        ("ghmirror.compare", compare.PASS_SECONDS),
    ]


def test_the_job_compares_both_tables_and_nothing_while_switched_off(
    hub_pool: ConnectionPool[Any], writer: Connection, owner: Connection
) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    core_pull(owner, hooked, 12, 2000)
    core_review(owner, hooked, 41)

    def context(on: bool) -> SimpleNamespace:
        features = Switches("local", frozenset({GITHUB_MIRROR}) if on else frozenset())
        return SimpleNamespace(pool=hub_pool, clock=FixedClock(NOW), config=SimpleNamespace(features=features))

    compare.run_job(context(False))
    assert causes(writer) == {}
    compare.run_job(context(True))
    assert len(causes(writer)) == 2
    assert compare.run(context(True), clock=lambda: NOW, pages=1) == 2
