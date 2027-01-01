"""U-HUB-pulls-title-links (ADR-1137 sections 3 and 6): the writers of a core pull request - the reader
(`agent_hub.pulls.store.write_pull`) and the hand-off of a delivery (`agent_hub.pulls.handoff.write_pull`) - write the
title's task link (`agent_hub.pulls.tasks.link_title`) in their transaction when the pull request is new or its title
changed, never on a write that keeps the title; the link claims the pull request (`hub.core_pull.claimed`), and the
read routes answer the responsible task and `task=none` as before. Both take the repository's claim lock before they
lock the pull request's row (`tasks.lock_claims`), the order of the close or reopen of a task, so they never wait for
such a close while it waits for their row."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull as PayloadPull
from agent_doubles.github.repos import Repo as PayloadRepo
from agent_hub.pulls import handoff, store
from agent_hub.pulls.graphql import Pull
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, Seed
from tests.platform.hub.pulls.routes.test_claim_races import link_row, settle

NAME = "invented-org/titles"
Write = Callable[[Desk, int, str, int], None]


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def at(desk: Desk, seconds: int) -> datetime:
    return desk.hub.clock() + timedelta(seconds=seconds)


def by_reader(desk: Desk, number: int, title: str, seconds: int) -> None:
    """The reader writes the pull request in full (`store.write_pull`)."""
    now = at(desk, seconds)
    pull = Pull(
        number=number,
        title=title,
        author="octocat",
        draft=False,
        labels=(),
        state="open",
        base="develop",
        head=f"feature-{number}",
        head_sha=SHA_A,
        base_sha=SHA_A,
        merged_by=None,
        created_at=now,
        updated_at=now,
        merged_at=None,
        closed_at=None,
        review_decision=None,
        mergeable="MERGEABLE",
        rollup=None,
        comment_count=0,
        comments=(),
        comments_cursor=None,
        checks=(),
        checks_cursor=None,
    )
    with desk.hub.pool.connection() as connection, connection.transaction():
        (repo,) = [found for found in store.listed(connection) if found.full_name == NAME]
        store.write_pull(connection, repo, pull, store.Context(), cause="read", now=now)


def payload_of(number: int, title: str, now: datetime, action: str = "edited") -> dict[str, Any]:
    """A `pull_request` delivery of GitHub."""
    double = PayloadRepo("Invented-Org", "Titles", 7, 70, "Organization", False, "main", None, 0)
    double.refs[f"refs/heads/feature-{number}"] = SHA_A
    return gh.pull_request(
        double,
        PayloadPull(number, 1000 + number, title, None, f"feature-{number}", "develop", False, "open", "octocat", 1),
        action,
        int(now.timestamp()),
    )


def by_delivery(desk: Desk, number: int, title: str, seconds: int) -> None:
    """The hand-off writes a `pull_request` delivery (`handoff.write_pull`)."""
    now = at(desk, seconds)
    fields = handoff.pull_fields(payload_of(number, title, now))
    assert fields is not None
    with desk.hub.pool.connection() as connection, connection.transaction():
        (repo,) = handoff.listed_repos(connection, NAME)
        assert handoff.write_pull(connection, repo, number, fields=fields, seq=seconds + 1, now=now)


WRITERS = [pytest.param(by_reader, id="reader"), pytest.param(by_delivery, id="hand-off")]


def task_with(desk: Desk, seed: Seed, prefix: str) -> str:
    """A task of the organization whose ID starts with `prefix` (8 hex digits): the tasks a test makes share the prefix
    of their creation time (UUIDv7). The copy takes a number and a rank of its own (the triggers `task_number` and
    `task_rank_assign`): a copied rank breaks `task_rank_unique` of migration `20261214072649_boards`."""
    scene = desk.scene
    task = seed.task(scene.wg, scene.writer.id)
    copy = f"{prefix}-0000-7000-8000-{seed.id()[-12:]}"
    seed.run(
        "INSERT INTO hub.task SELECT (jsonb_populate_record(NULL::hub.task, to_jsonb(t)"
        " || jsonb_build_object('id', %(copy)s::text, 'number', NULL, 'rank', NULL))).* FROM hub.task t"
        " WHERE t.id = %(task)s",
        {"copy": copy, "task": task},
    )
    return copy


def title_links(desk: Desk, repo: str, number: int) -> list[str]:
    rows = desk.fleet.rows(
        "SELECT task_id FROM hub.core_pull_task WHERE repo_id = %s AND number = %s AND source = 'title'"
        " ORDER BY at, id",
        repo,
        number,
    )
    return [str(row[0]) for row in rows]


def claimed(desk: Desk, repo: str, number: int) -> bool:
    rows = desk.fleet.rows("SELECT claimed FROM hub.core_pull WHERE repo_id = %s AND number = %s", repo, number)
    return bool(rows[0][0])


def answered(desk: Desk, number: int) -> dict[str, Any] | None:
    """The responsible task the route of one pull request answers."""
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/{NAME}/{number}")
    assert response.status_code == 200, response.text
    task: dict[str, Any] | None = response.json()["task"]
    return task


def without_task(desk: Desk) -> set[int]:
    """The numbers `task=none` lists."""
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls", params={"task": "none"})
    assert response.status_code == 200, response.text
    return {item["number"] for item in response.json()["pulls"]}


@pytest.mark.parametrize("write", WRITERS)
def test_a_new_pull_request_whose_title_names_one_task_is_linked_to_it(desk: Desk, seed: Seed, write: Write) -> None:
    repo = seed.repo(NAME)
    task = task_with(desk, seed, "0aaaaaaa")
    write(desk, 1, "0aaaaaaa - Hub pulls: the title link", 1)
    assert title_links(desk, repo, 1) == [task]
    assert claimed(desk, repo, 1)
    found = answered(desk, 1)
    assert found is not None
    assert (found["id"], found["via"]) == (task, "title")
    assert 1 not in without_task(desk)


@pytest.mark.parametrize("write", WRITERS)
def test_a_title_changed_to_another_task_links_that_one_and_an_unchanged_title_nothing(
    desk: Desk, seed: Seed, write: Write
) -> None:
    repo = seed.repo(NAME)
    first, second = task_with(desk, seed, "0aaaaaaa"), task_with(desk, seed, "0bbbbbbb")
    write(desk, 1, "0aaaaaaa - First", 1)
    write(desk, 1, "0bbbbbbb - Second", 2)
    assert title_links(desk, repo, 1) == [first, second]
    found = answered(desk, 1)
    assert found is not None
    assert (found["id"], found["via"]) == (second, "title")
    # a title that named no task yet: a write that keeps it writes no link, even once a task matches (not on every
    # write); the route still answers the task of the stored title
    write(desk, 2, "0ccccccc - Later", 3)
    assert title_links(desk, repo, 2) == []
    third = task_with(desk, seed, "0ccccccc")
    write(desk, 2, "0ccccccc - Later", 4)
    assert title_links(desk, repo, 2) == []
    assert not claimed(desk, repo, 2)
    found = answered(desk, 2)
    assert found is not None
    assert (found["id"], found["via"]) == (third, "title")
    assert without_task(desk) == set()


@pytest.mark.parametrize("write", WRITERS)
def test_an_ambiguous_or_unknown_prefix_links_nothing(desk: Desk, seed: Seed, write: Write) -> None:
    repo = seed.repo(NAME)
    task_with(desk, seed, "0ddddddd")
    task_with(desk, seed, "0ddddddd")
    write(desk, 1, "0ddddddd - Two tasks match", 1)
    write(desk, 2, "0eeeeeee - No task matches", 2)
    write(desk, 3, "No prefix at all", 3)
    assert [title_links(desk, repo, number) for number in (1, 2, 3)] == [[], [], []]
    assert [claimed(desk, repo, number) for number in (1, 2, 3)] == [False, False, False]
    assert [answered(desk, number) for number in (1, 2, 3)] == [None, None, None]
    assert without_task(desk) == {1, 2, 3}


def test_any_delivery_that_ties_a_title_the_hub_had_missed_begins_the_pass_of_the_links(desk: Desk, seed: Seed) -> None:
    """The delivery of the edited title was lost, and the next one of the pull request, of whatever action, writes the
    title's link: the stored states of the task's links follow at once (`Reads.moved`). Red before: only a delivery
    that says itself that the title changed began the pass."""
    repo = seed.repo(NAME)
    by_delivery(desk, 1, "No task yet", 1)
    task = task_with(desk, seed, "0aaaaaaa")

    def handed(title: str, seconds: int) -> bool:
        now = at(desk, seconds)
        with desk.hub.pool.connection() as connection, connection.transaction():
            reads = handoff.hand_off_safely(
                connection, "pull_request", payload_of(1, title, now, "synchronize"), seconds, now
            )
        assert isinstance(reads, handoff.Reads)
        return reads.moved

    assert handed("0aaaaaaa - The title the hub missed", 2)
    assert title_links(desk, repo, 1) == [task]
    assert not handed("0aaaaaaa - The title the hub missed", 3)  # the title it has
    assert not handed("0eeeeeee - No task matches", 4)


def waits_before_the_row(desk: Desk, seed: Seed, repo: str, write: Callable[[], None]) -> bool:
    """Hold the repository's claim lock with an uncommitted `created` link (the lock of `hub.core_pull_claimed()`, as a
    close of a task holds it while it updates the pull request rows), run `write` on another connection until it waits
    for a lock, and probe whether the pull request's row is still free; then commit the link and wait for `write`."""
    task = seed.task(desk.scene.wg, desk.scene.writer.id)
    pool = desk.hub.pool
    free = False
    # not a context manager: leaving one waits for a stuck write, and `settle` must be able to give up on it
    workers = ThreadPoolExecutor(max_workers=1)
    try:
        with pool.connection() as one, pool.connection() as probe:
            with one.transaction():
                link_row(seed, repo, 9, task, "created")(one)
                worker = workers.submit(write)
                deadline = time.monotonic() + 10
                waiting = False
                while not worker.done() and time.monotonic() < deadline and not waiting:
                    rows = probe.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                        " AND datname = current_database() AND pid <> pg_backend_pid()"
                    ).fetchone()
                    probe.commit()
                    waiting = rows is not None and rows[0] > 0
                    time.sleep(0.01)
                assert waiting
                try:
                    with probe.transaction():
                        probe.execute(
                            "SELECT 1 FROM hub.core_pull WHERE repo_id = %s AND number = 1 FOR UPDATE NOWAIT",
                            (repo,),
                        )
                    free = True
                except psycopg.errors.LockNotAvailable:
                    free = False

            def cancel() -> None:
                """End the write's statement: the write runs on a connection of its own, the only active one of this
                test's database besides the probe."""
                probe.execute(
                    "SELECT pg_catalog.pg_cancel_backend(pid) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND pid <> pg_backend_pid() AND state = 'active'"
                )
                probe.commit()

            settle(worker, workers, cancel)
    finally:
        workers.shutdown(wait=False, cancel_futures=True)
    return free


@pytest.mark.parametrize("write", WRITERS)
def test_a_writer_takes_the_claim_lock_before_the_row_of_its_pull_request(desk: Desk, seed: Seed, write: Write) -> None:
    """A close of a task takes the repository's claim lock and then updates the pull request rows; a writer that locked
    its row first and then waited for that lock (its title link) would deadlock with it."""
    repo = seed.repo(NAME)
    task = task_with(desk, seed, "0aaaaaaa")
    seed.pull(repo, 1, updated_at=desk.hub.clock())
    assert waits_before_the_row(desk, seed, repo, lambda: write(desk, 1, "0aaaaaaa - Renamed", 5))
    assert title_links(desk, repo, 1) == [task]
    assert claimed(desk, repo, 1)
