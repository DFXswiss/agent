"""U-HUB-release (stored totals, KONZEPT E-101, migration `20270101203000_release_total`): which change marks whose
totals of a release, that `GET /v1/me/release-reviews` names no total while a mark stands and the right one after the
job, that no count hides a later change (`agent_hub.release.totals`), and that the commit of a change and the end of a
grant reach the open page within a second (CONTRIBUTING E-105).

Red on the old state: the request counted both totals itself, and the hub knew no such table."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from importlib.resources import files
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.jobs import runner as job_runner
from agent_hub.pulls import frames
from agent_hub.release import totals
from agent_hub.release.jobs import JOBS
from agent_hub.stream.bus import JOB_CHANNEL, ORGANIZATIONS_JOB, STREAM_CHANNEL, decode
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import REPO, repo_id
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.release.support import HEAD, NUMBER
from tests.platform.hub.release.test_release_reviews import Page
from tests.platform.hub.release.test_release_reviews_across import PATH, organization, workgroup

STEM = "20270101203000_release_total"
KEPT = "SELECT person_id, repo, number, reviews, places, until FROM hub.release_total ORDER BY 1, 2, 3"


@pytest.fixture
def page(checkpoints: Checkpoints) -> Page:
    """The scene's release, its totals counted; the writer has one grant for it."""
    made = Page.opened(checkpoints)
    settle(made)
    return made


class Heard:
    """What every hub process hears on the bus since the page's totals were counted."""

    def __init__(self, listener: psycopg.Connection[Any]) -> None:
        self.listener = listener
        listener.execute(f"LISTEN {STREAM_CHANNEL}")

    def persons(self, timeout: float = 0.2) -> list[tuple[str, dict[str, Any]]]:
        """The persons who got a frame `pulls` since the last look, each with its data."""
        items = [decode(found.payload).item for found in self.listener.notifies(timeout=timeout) if found.payload]
        return [
            (str(item.audience.id), dict(item.data))
            for item in items
            if (item.audience.kind, item.frame) == ("user", "pulls")
        ]


@pytest.fixture
def heard(page: Page, migrated_db: HubDatabase) -> Iterator[Heard]:
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        yield Heard(listener)


def settle(page: Page) -> Any:
    """One pass of the job `release.totals`."""
    [job] = [item for item in JOBS if item.name == "release.totals"]
    return job.run(page.desk.hub.app.state.hub)


def named(page: Page, **query: Any) -> tuple[Any, Any]:
    """The two totals the answer names now."""
    status, body = error(page.writer.browser.get(PATH, params={"repo": REPO, "number": NUMBER, **query}))
    assert status == 200, body
    return body["reviews_total"], body["places_total"]


def marks(page: Page) -> set[tuple[str | None, str | None]]:
    """The persons and organizations that wait for the job."""
    rows = page.desk.rows("SELECT person_id::text, org_id::text FROM hub.release_total_due")
    return {(person, org) for person, org in rows}


def test_an_answer_names_a_total_only_once_it_is_counted(page: Page) -> None:
    assert named(page) == (1, 1)
    org = organization(page, 1)
    assert named(page) == (None, None)
    settle(page)
    assert named(page) == (2, 1)
    workgroup(page, org, 1)
    assert named(page) == (None, None)
    settle(page)
    assert (named(page), marks(page)) == ((2, 2), set())
    # the rows of a page are there all the time, and its cursor says that there is more
    page.desk.execute("UPDATE hub.merge_grant SET release = release, until = now() + interval '1 day'")
    status, body = error(
        page.writer.browser.get(PATH, params={"repo": REPO, "number": NUMBER, "part": "places", "limit": 1})
    )
    assert (status, len(body["places"]), body["total"], body["next_before"] is None) == (200, 1, None, False)


def test_an_empty_answer_has_the_totals_0_while_a_mark_stands(page: Page) -> None:
    organization(page, 1)
    assert named(page, number=NUMBER + 1) == (0, 0)


WRITER, ORG = ("writer", None), (None, "org")
GRANTED = " WHERE wg_id = %(wg)s AND person_id = %(writer)s"
REMOVED = "UPDATE hub.org_member SET removed_seq = 99 WHERE principal_id = %(writer)s"
MEMBER_GONE = "DELETE FROM hub.org_member WHERE principal_id = %(writer)s"
REVOKED = "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %(wg)s AND user_id = %(writer)s"
ACCESS_GONE = "DELETE FROM hub.wg_access WHERE wg_id = %(wg)s AND user_id = %(writer)s"
ALSO_ATTENTION = (REMOVED, MEMBER_GONE, REVOKED, ACCESS_GONE)
"""The changes that end a membership or an access: they move the person's tasks per organization as well, so the
triggers of migration `20270102011540_attention_org_total` wake the job `attention.organizations` with the commit."""


@pytest.mark.parametrize(
    ("statement", "expected", "after"),
    [
        # the membership
        (REMOVED, {WRITER}, (0, 0)),
        ("UPDATE hub.org_member SET role = 'admin' WHERE principal_id = %(writer)s", set(), (1, 1)),
        (MEMBER_GONE, {WRITER}, (0, 0)),
        # the release
        ("UPDATE hub.core_pull SET release = false WHERE org_id = %(org)s", {ORG}, (0, 0)),
        ("UPDATE hub.core_pull SET base = 'develop' WHERE org_id = %(org)s", {ORG}, (0, 0)),
        ("UPDATE hub.core_pull SET head = 'hotfix' WHERE org_id = %(org)s", {ORG}, (0, 0)),
        ("UPDATE hub.core_pull SET state = 'closed', head_sha = repeat('9', 40) WHERE org_id = %(org)s", set(), (1, 1)),
        ("UPDATE hub.core_repo SET coordinated = false WHERE org_id = %(org)s", {ORG}, (0, 0)),
        ("UPDATE hub.core_repo SET unlisted_at = now() WHERE org_id = %(org)s", {ORG}, (0, 0)),
        ("UPDATE hub.core_repo SET full_name = 'dfxswiss/renamed' WHERE org_id = %(org)s", {ORG}, (0, 0)),
        ("UPDATE hub.core_repo SET reader = reader WHERE org_id = %(org)s", set(), (1, 1)),
        (
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at)"
            " VALUES (%(repo)s, %(number)s, %(org)s, %(head)s, 'main', %(fork)s, true, now(), now())",
            {ORG},
            (0, 0),
        ),
        # the grants
        ("UPDATE hub.merge_grant SET revoked_at = now(), revoked_by = %(writer)s" + GRANTED, {WRITER}, (1, 0)),
        ("UPDATE hub.merge_grant SET until = now() + interval '9 years'" + GRANTED, {WRITER}, (1, 1)),
        ("UPDATE hub.merge_grant SET set_at = now()" + GRANTED, set(), (1, 1)),
        ("UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %(wg)s AND user_id = %(writer)s", {WRITER}, (1, 0)),
        (REVOKED, {WRITER}, (1, 0)),
        (ACCESS_GONE, {WRITER}, (1, 0)),
        ("UPDATE hub.wg SET archived_seq = 99 WHERE id = %(wg)s", {ORG}, (1, 0)),
        ("UPDATE hub.wg SET session_vm_cpus = 2 WHERE id = %(wg)s", set(), (1, 1)),
    ],
)
def test_a_change_marks_whom_it_moves_and_the_job_counts_it(
    page: Page,
    migrated_db: HubDatabase,
    statement: str,
    expected: set[tuple[str | None, str | None]],
    after: tuple[int, int],
) -> None:
    """A change that moves a total wakes the job with its commit, and no other change does. Only the end of a membership
    or an access wakes one more job (`ALSO_ATTENTION`)."""
    desk = page.desk
    ids = {"writer": page.writer.id, "org": desk.org, "wg": desk.wg}
    values = {**ids, "repo": repo_id(page.checkpoints), "number": NUMBER, "head": HEAD}
    values["fork"] = Jsonb({"fork": True, "heavy_rows_v2": "success", "rules_files": "none"})
    assert named(page) == (1, 1)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        listener.execute(f"LISTEN {JOB_CHANNEL}")
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(statement, values)
            assert list(listener.notifies(timeout=0.05)) == []  # not before the commit
        woken = [found.payload for found in listener.notifies(timeout=0.2)]
    also = [ORGANIZATIONS_JOB] if statement in ALSO_ATTENTION else []
    assert sorted(woken) == [*also, *([totals.JOB] if expected else [])]
    assert marks(page) == {(ids.get(person or ""), ids.get(org or "")) for person, org in expected}
    settle(page)
    assert named(page) == after
    # what the job stored is what a count over everybody finds
    kept = desk.rows(KEPT)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.release_total")
        everybody = [row[0] for row in connection.execute("SELECT DISTINCT principal_id FROM hub.org_member")]
        connection.execute(totals._COUNT, {"ids": everybody, "now": desk.hub.clock()})
    assert desk.rows(KEPT) == kept


def test_the_end_of_a_grant_moves_the_total_without_a_change(page: Page) -> None:
    """A workgroup counts until the last of its grants ends; then the answer names no total until the job ran."""
    desk, clock = page.desk, page.desk.hub.clock
    wg = workgroup(page, str(desk.org), 1)
    desk.execute("UPDATE hub.merge_grant SET until = %s WHERE wg_id = %s", clock() + timedelta(minutes=5), wg)
    settle(page)
    assert named(page) == (1, 2)
    clock.advance(301)
    assert (named(page), marks(page)) == ((1, None), set())
    settle(page)
    assert named(page) == (1, 1)
    # a second grant without an end keeps the workgroup
    for until in (clock() + timedelta(minutes=5), None):
        desk.execute(
            "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, until, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'main', true, %s, %s, %s)",
            *(new_id(), desk.org, wg, page.writer.id, until, desk.scene.admin.id, clock() - timedelta(hours=1)),
        )
        settle(page)
    clock.advance(301)
    assert named(page) == (1, 2)


def test_a_page_that_read_before_the_count_is_told_with_it(page: Page, heard: Heard) -> None:
    """The frame of the change reaches the page before the count, so its read names no number: the count sends a frame
    of its own. Red on the state before: it sent none, and the number waited for the page's timer."""
    hub, org = page.desk.hub, organization(page, 1)
    frames.send([org])
    assert (named(page), heard.persons()) == ((None, None), [])
    # the count itself sends it with its commit: a process that stops right after the commit leaves no page untold
    with hub.pool.connection() as connection, connection.transaction():
        assert totals.step(connection, hub.clock())
        assert heard.persons() == []
    # one frame, and it names one organization of the person: a page hears one organization alone
    assert heard.persons() == [(str(page.writer.id), {"org_id": org})]
    assert named(page) == (2, 1)
    # also when the count finds the number of before, because the page shows none since the change
    page.desk.execute("UPDATE hub.merge_grant SET until = now() + interval '9 years'")
    assert named(page) == (None, None)
    settle(page)
    assert (len(heard.persons()), named(page)) == (1, (2, 1))
    # without a mark there is nothing to tell, and nobody is told who keeps no release
    settle(page)
    assert heard.persons() == []
    page.desk.execute("UPDATE hub.core_pull SET release = false")
    settle(page)
    assert str(page.writer.id) in {person for person, _data in heard.persons()}
    page.desk.execute("UPDATE hub.merge_grant SET revoked_at = now(), revoked_by = person_id")
    settle(page)
    assert (heard.persons(), marks(page)) == ([], set())


async def _until(condition: Callable[[], object]) -> None:
    """Wait for `condition`, within the second every event has (CONTRIBUTING E-105)."""
    async with asyncio.timeout(1):
        while not condition():
            await asyncio.sleep(0.005)


def test_a_commit_and_the_end_of_a_grant_reach_the_page_at_once(page: Page, heard: Heard) -> None:
    """The real job in its loop, whose interval is an hour: only the commit of the change and then the end of the grant
    begin a pass, and each is told within a second."""
    desk, clock = page.desk, page.desk.hub.clock
    [job] = [item for item in JOBS if item.name == totals.JOB]
    assert job.wakeable
    still = replace(job, interval_seconds=3600, initial_delay_seconds=3600)
    until = clock() + timedelta(seconds=0.4)

    async def run() -> tuple[Any, Any]:
        jobs = job_runner.JobRunner([still], desk.hub.app.state.hub, workers=1, start_offsets=job_runner.no_offsets)
        jobs.start()
        try:
            await _until(lambda: totals.JOB in job_runner._LOOPS)
            await asyncio.to_thread(desk.execute, "UPDATE hub.merge_grant SET until = %s", until)
            await _until(lambda: heard.persons(0.01))
            first = await asyncio.to_thread(named, page)
            clock.advance(0.4)
            await _until(lambda: heard.persons(0.01))
            return first, await asyncio.to_thread(named, page)
        finally:
            await jobs.stop()

    assert asyncio.run(run()) == ((1, 1), (1, 0))


def test_a_pass_asks_for_the_next_one_when_its_work_falls_due(
    page: Page, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(totals, "next_pass", lambda job, seconds: asked.append((job, seconds)))
    settle(page)
    # the last call of a pass counts
    assert asked == [(totals.JOB, totals.AGAIN_SECONDS), (totals.JOB, totals.NET_SECONDS)]
    asked.clear()
    page.desk.execute("UPDATE hub.merge_grant SET until = %s", page.desk.hub.clock() + timedelta(seconds=7))
    settle(page)
    assert asked == [(totals.JOB, totals.AGAIN_SECONDS), (totals.JOB, 7.0)]
    asked.clear()
    # another process counts, or the pass fails: this one looks again soon, since that process may not come through
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (totals.LOCK,))
        settle(page)
    assert asked == [(totals.JOB, totals.AGAIN_SECONDS)]
    asked.clear()
    monkeypatch.setattr(totals, "step", lambda _connection, _now: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        settle(page)
    assert asked == [(totals.JOB, totals.AGAIN_SECONDS)]


def test_marks_the_timer_finds_are_a_defect_of_the_event_path(
    page: Page, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    events = [0]
    monkeypatch.setattr(totals, "wakes", lambda _job: events[0])
    monkeypatch.setattr(totals, "_PASSES", totals._Passes())

    def found(*, event: bool, late: bool = False) -> bool:
        """A change, a pass that an event began or the timer, and the pass after it (`late`: woken by the event)."""
        caplog.clear()
        page.desk.execute("UPDATE hub.merge_grant SET until = now() + random() * interval '9 years'")
        events[0] += event
        assert settle(page) > 0
        assert "defect of the event path" not in caplog.text  # its wake may still be on its way
        events[0] += late
        settle(page)
        return "defect of the event path" in caplog.text

    assert not found(event=False)  # the first pass of a process finds what came before it
    assert found(event=False)
    assert not found(event=True)
    assert not found(event=False, late=True)
    # a pass that fails leaves its marks to the next one
    with monkeypatch.context() as broken:
        broken.setattr(totals, "step", lambda _connection, _now: 1 / 0)
        events[0] += 1
        with pytest.raises(ZeroDivisionError):
            settle(page)
    assert not found(event=False)


def test_a_change_during_the_count_keeps_its_mark(page: Page, migrated_db: HubDatabase) -> None:
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        with other.transaction():
            other.execute("UPDATE hub.core_repo SET coordinated = false WHERE org_id = %s", (page.desk.org,))
            settle(page)
            assert named(page) == (1, 1)  # not committed: as before
        assert marks(page) == {(None, str(page.desk.org))}
        # another process counts: this one leaves the marks alone
        with other.transaction():
            other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (totals.LOCK,))
            assert settle(page) == 0
        assert len(marks(page)) == 1
    assert settle(page) == 1
    assert named(page) == (0, 0)


def test_many_marks_and_persons_are_counted_in_steps(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(totals, "MARKS_MAX", 2)
    monkeypatch.setattr(totals, "PERSONS_MAX", 1)
    for place in range(3):
        organization(page, place)
    [(waiting,)] = page.desk.rows("SELECT count(*) FROM hub.release_total_due")
    assert waiting > 2
    assert settle(page) == waiting
    assert (named(page), marks(page)) == ((4, 1), set())


def test_the_migration_counts_the_rows_there_are(page: Page, owner: psycopg.Connection[Any]) -> None:
    """The migration itself over the rows of the hub before it: it marks everybody, and the first pass counts them."""
    kept = page.desk.rows(KEPT)
    assert kept
    for table, trigger in owner.execute(
        "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
        " JOIN pg_proc p ON p.oid = t.tgfoid WHERE p.proname = 'release_total_mark'"
    ).fetchall():
        owner.execute(f"DROP TRIGGER {trigger} ON hub.{table}")
    owner.execute("DROP FUNCTION hub.release_total_mark()")
    owner.execute("DROP TABLE hub.release_total, hub.release_total_due")
    [(writer,)] = page.desk.rows("SELECT current_user")
    text = files("agent_hub.db").joinpath("migrations", f"{STEM}.sql").read_text(encoding="utf-8")
    with owner.transaction():
        owner.execute(text.replace("{writer}", f'"{writer}"'))
    assert (marks(page), named(page)) == ({(None, None)}, (None, None))
    settle(page)
    assert (page.desk.rows(KEPT), named(page)) == (kept, (1, 1))
