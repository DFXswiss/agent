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
from agent_hub.crypto.ids import uuid7
from agent_hub.features import GITHUB_MIRROR, Switches
from agent_hub.ghmirror import compare, jobs, projector
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghmirror.support import HEAD, Connection, Sent, counts, deliver, double, one, pull, review_text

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
