"""U-HUB-operations review claim and records (ADR-1145, docs/platform/pull-request-records.md, "What follows a record
instead of a comment"; `agent_hub.operations.reviews.claim` with `records`): while the switch `records_decide` is on,
a review comment of a pull request of a listed coordinated core repository claims nothing - the uniqueness of its review
record (`hub.pull_record`, `agent_hub.records.store.insert_record`) takes the claim's place; a comment of any other pull
request, and every comment while the switch is off, claims as before."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.operations import reviews
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.operations.support import tag
from tests.platform.hub.records.test_store import HEAD, NOW, NUMBER, Explaining, Scene, make_scene

KEPT = tag("dfxswiss/agent#7")
UNWATCHED = tag("dfxswiss/agent#8")


def watch(owner: psycopg.Connection[Any], scene: Scene, link: str, repo: UUID | None) -> None:
    """The workgroup's link of a pull request and its watch, naming the core pull request it resolved to."""
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        (scene.wg, link, scene.task, scene.session, NOW),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'clean', %s, %s, %s, %s)",
        (scene.wg, link, NOW, NOW, repo, None if repo is None else NUMBER),
    )


def facts(link: str) -> reviews.ReviewFacts:
    return reviews.ReviewFacts.model_validate(
        {
            "review": True,
            "run": "first",
            "head": HEAD,
            "defects": 0,
            "blocks_merge": None,
            "posted": [],
            "pull": {"epoch": 1, "tag": link},
        }
    )


def claim(writer: psycopg.Connection[Any], scene: Scene, link: str, *, records: bool) -> bool:
    with writer.transaction():
        return reviews.claim(
            writer, "github.comment", facts(link), wg_id=scene.wg, operation=uuid7(), now=NOW, records=records
        )


def claims(writer: psycopg.Connection[Any], scene: Scene) -> int:
    row = writer.execute("SELECT count(*) FROM hub.review_claim WHERE wg_id = %s", (scene.wg,)).fetchone()
    assert row is not None
    return int(row[0])


def test_with_records_a_review_of_a_core_pull_request_claims_nothing(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    assert claim(writer, scene, KEPT, records=True)
    assert claim(writer, scene, KEPT, records=True)  # the record's uniqueness refuses a second one, not the claim
    assert claims(writer, scene) == 0
    pull = facts(KEPT).pull
    assert pull is not None
    assert reviews.recorded(writer, pull, scene.wg)


def test_off_or_for_another_pull_request_the_claim_holds_as_before(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    watch(owner, scene, UNWATCHED, None)  # a pull request the watch did not resolve to a core pull request
    assert claim(writer, scene, KEPT, records=False)
    assert not claim(writer, scene, KEPT, records=False)  # ADR-1145: the second review of the head is refused
    assert claim(writer, scene, UNWATCHED, records=True)
    assert not claim(writer, scene, UNWATCHED, records=True)
    unknown = tag("dfxswiss/agent#9")  # a tag no link of the workgroup names
    assert claim(writer, scene, unknown, records=True)
    assert claims(writer, scene) == 3


def test_a_repository_the_hub_does_not_coordinate_or_no_longer_lists_keeps_the_claim(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    for change in ("coordinated = false", "unlisted_at = now()"):
        scene = make_scene(writer)
        watch(owner, scene, KEPT, scene.repo)
        owner.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", (scene.repo,))
        assert claim(writer, scene, KEPT, records=True)
        assert not claim(writer, scene, KEPT, records=True)
        assert claims(writer, scene) == 1


def test_the_recorded_pull_statement_reads_by_keys(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`reviews.RECORDED_PULL` (ADR-1191: every statement under an endpoint within 100 ms): with scans off it finds
    the watch by its primary key and the repository by its key - no sequential scan, no sort."""
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    pull = facts(KEPT).pull
    assert pull is not None
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        assert reviews.recorded(explaining, pull, scene.wg)
    [(query, plan)] = explaining.plans
    assert query == reviews.RECORDED_PULL
    assert "Seq Scan" not in plan, plan
    assert "Sort" not in plan, plan
    assert "pr_link_watch_pkey" in plan, plan
    assert "core_repo_pkey" in plan, plan
