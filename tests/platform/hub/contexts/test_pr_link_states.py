"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, KONZEPT E-101): the stored state of each linked pull request
and the stored figures of a workgroup's links (`agent_hub.contexts.linkstates`) - its rules on facts alone, the job
against a real database, and that the lists answer the stored rows as they stand."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.contexts import linkstates, store
from agent_hub.contexts.linkstates import Fact, LinkStates, age_class, rows_of
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.contexts.support import (
    NO_REASONS,
    Checkpoints,
    auto_state,
    error,
    job_context,
    link_pass,
    merge_account,
    stored_states,
    tied,
)
from tests.platform.hub.contexts.test_pr_stale_people import linked, path, put_person

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
HOUR = 3600.0
PERSON = uuid4()
FACT = Fact(
    epoch=1,
    tag="a",
    root=(1, "a"),
    created_at=NOW - timedelta(hours=30),
    outcome=None,
    outcome_seen_at=None,
    sealed=True,
    worked=False,
    person=PERSON,
    watch=None,
    watch_at=None,
    tied=False,
    named=False,
    listed=False,
    readable=False,
    core=None,
    core_at=None,
    opened_at=None,
    read=None,
    read_at=None,
    read_error=None,
    auto=None,
    obligated=False,
)
"""A link nobody named to the hub."""
CORE = replace(FACT, tied=True, listed=True, readable=True, core="open", core_at=NOW, opened_at=NOW - timedelta(days=4))
"""A link tied to an open pull request of the hub's reader."""
NAMED = replace(FACT, named=True, read="open", read_at=NOW)
"""A link whose pull request the hub read itself."""
EARLIER, LATER = NOW - timedelta(minutes=5), NOW + timedelta(minutes=5)


def shown(*links: Fact) -> tuple[str, str | None]:
    """The state and reason of the pull request of `links`, which every row of it carries."""
    found = {(row.state, row.reason) for row in rows_of(links, set(), NOW)}
    assert len(found) == 1
    return found.pop()


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (FACT, ("unknown", "not_tied")),
        # a state only a device reports never makes a link open
        (replace(FACT, watch="clean", watch_at=NOW), ("unknown", "not_tied")),
        (replace(FACT, watch="conflict", watch_at=NOW), ("unknown", "not_tied")),
        (replace(FACT, tied=True), ("unknown", "not_core")),
        (replace(FACT, tied=True, listed=True, readable=True), ("unknown", "not_read_yet")),
        (replace(FACT, tied=True, listed=True), ("unknown", "read_failed")),
        (replace(FACT, named=True), ("unknown", "not_read_yet")),
        (replace(FACT, named=True, read_error="forbidden"), ("unknown", "read_failed")),
        (replace(FACT, named=True, read_error="not_installed"), ("unknown", "not_core")),
        (replace(NAMED, read_error="failed"), ("unknown", "read_failed")),
        (CORE, ("open", None)),
        (NAMED, ("open", None)),
        # the reader's row outlives its repository's listing: an open one says nothing any more, an ended one stays true
        (replace(CORE, listed=False), ("unknown", "not_core")),
        (replace(CORE, readable=False), ("unknown", "read_failed")),
        (replace(CORE, listed=False, core="merged"), ("ended", "merged")),
        (replace(CORE, readable=False, core="closed"), ("ended", "closed")),
        (replace(CORE, core="merged"), ("ended", "merged")),
        # and the hub's own read of such a pull request counts, unless the reader saw an end later
        (replace(CORE, listed=False, read="open", read_at=EARLIER), ("open", None)),
        (replace(CORE, readable=False, core="closed", read="open", read_at=LATER), ("open", None)),
        (replace(CORE, readable=False, core="closed", read="open", read_at=EARLIER), ("ended", "closed")),
        (replace(CORE, core="closed", read="open", read_at=LATER), ("ended", "closed")),
        (replace(NAMED, read="closed"), ("ended", "closed")),
        # what a device reported: a merge is final, a close only while the hub read nothing newer
        (replace(FACT, outcome="merged", outcome_seen_at=EARLIER), ("ended", "merged")),
        (replace(FACT, outcome="closed", outcome_seen_at=EARLIER), ("ended", "closed")),
        (replace(FACT, watch="closed", watch_at=EARLIER), ("ended", "closed")),
        (replace(CORE, outcome="merged", outcome_seen_at=EARLIER), ("ended", "merged")),
        (replace(CORE, outcome="closed", outcome_seen_at=EARLIER), ("open", None)),
        (replace(CORE, outcome="closed", outcome_seen_at=LATER), ("ended", "closed")),
        (replace(CORE, watch="closed", watch_at=LATER), ("ended", "closed")),
        (replace(CORE, core_at=None, outcome="closed", outcome_seen_at=LATER), ("open", None)),
    ],
)
def test_the_state_of_a_link_and_its_reason(fact: Fact, expected: tuple[str, str | None]) -> None:
    assert shown(fact) == expected


def test_the_links_of_one_pull_request_have_one_state_and_one_of_them_counts() -> None:
    """The newest thing the hub holds decides for every link of the pull request; a link that goes on keeps a reported
    close from ending it, the best tied link names why the state is unknown, and the counted link is one that goes on,
    a watched one first, then the newest."""
    second = replace(FACT, tag="b", created_at=NOW - timedelta(hours=2))
    assert shown(CORE, second) == ("open", None)
    assert shown(
        replace(CORE, core="closed", core_at=EARLIER), replace(second, named=True, read="open", read_at=NOW)
    ) == (
        "open",
        None,
    )
    ended = replace(second, outcome="closed", outcome_seen_at=LATER)
    assert shown(CORE, ended) == ("open", None)
    assert shown(FACT, ended) == ("unknown", "not_tied")
    assert shown(replace(FACT, outcome="closed", outcome_seen_at=NOW), ended) == ("ended", "closed")
    assert shown(FACT, replace(second, outcome="merged", outcome_seen_at=NOW)) == ("ended", "merged")
    assert shown(FACT, replace(second, tied=True, listed=True, readable=True)) == ("unknown", "not_read_yet")

    def counted(*links: Fact) -> list[str]:
        return [row.tag for row in rows_of(links, set(), NOW) if row.counted]

    assert counted(FACT, second) == ["b"]
    assert counted(replace(FACT, worked=True), second) == ["a"]
    assert counted(FACT, replace(ended, worked=True)) == ["a"]


def test_the_age_counts_from_githubs_opening_else_from_the_oldest_link_that_goes_on() -> None:
    old = replace(FACT, tag="b", created_at=NOW - timedelta(days=9), outcome="closed", outcome_seen_at=EARLIER)
    young = replace(FACT, tag="c", created_at=NOW - timedelta(hours=1))
    assert {row.opened_at for row in rows_of([CORE, young], set(), NOW)} == {CORE.opened_at}
    assert {row.opened_at for row in rows_of([FACT, old, young], set(), NOW)} == {FACT.created_at}
    assert {row.opened_at for row in rows_of([old], set(), NOW)} == {old.created_at}


@pytest.mark.parametrize("bound", [24, 72, 168])
def test_an_age_class_begins_after_its_bound(bound: int) -> None:
    before = {24: 0, 72: 24, 168: 72}[bound]
    exactly = NOW - timedelta(hours=bound)
    assert age_class(exactly, NOW) == before
    assert age_class(exactly - timedelta(microseconds=1), NOW) == bound


def test_only_the_counted_open_link_has_facts_of_its_watch_and_its_place_in_the_order() -> None:
    """The order `need`: a conflict, a link past the bound, a stopped auto-merge, a state not known yet or a link no
    client can open, then the clean ones."""

    def one(fact: Fact, *, untold: bool = False) -> tuple[str | None, bool, str | None, int]:
        [row] = rows_of([fact], {fact.key} if untold else set(), NOW)
        return row.kept, row.untold, row.auto, row.rank

    assert one(replace(CORE, watch="conflict"), untold=True) == ("conflict", True, None, 0)
    assert one(replace(CORE, watch="clean", auto="stopped"), untold=True) == ("clean", True, "stopped", 1)
    assert one(replace(CORE, watch="clean", auto="stopped")) == ("clean", False, "stopped", 2)
    assert one(replace(CORE, watch="checking")) == ("checking", False, None, 3)
    assert one(CORE) == ("unknown", False, None, 3)
    assert one(replace(CORE, watch="clean", sealed=False)) == ("clean", False, None, 3)
    assert one(replace(CORE, watch="clean", auto="waiting")) == ("clean", False, "waiting", 4)
    # an ended or unknown link has none, whatever its watch row keeps
    assert one(replace(CORE, core="closed", watch="conflict", auto="waiting"), untold=True) == (None, False, None, 5)
    assert one(replace(FACT, watch="conflict", auto="waiting"), untold=True) == (None, False, None, 5)
    # a link that does not count for its pull request has none either
    other = replace(FACT, tag="b", worked=True)
    by_tag = {row.tag: row for row in rows_of([replace(CORE, watch="conflict"), other], set(), NOW)}
    assert (by_tag["a"].counted, by_tag["a"].kept, by_tag["b"].kept) == (False, None, "unknown")


# --- the job against the database ------------------------------------------------------------------------------------


def watched(checkpoints: Checkpoints, link: str, state: str) -> None:
    """The row of the conflict watch of a link as a device's report left it."""
    conflict = state == "conflict"
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, conflict_since, conflict_at,"
        " checked_at, polled_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s)",
        checkpoints.scene.wg,
        link,
        state,
        "K" * 42 + "A" if conflict else None,
        *[checkpoints.outbox.hub.clock() - timedelta(hours=1) if conflict else None] * 2,
        *[checkpoints.outbox.hub.clock() - timedelta(hours=1)] * 2,
    )


def close(checkpoints: Checkpoints, task: str) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)


def state_of(checkpoints: Checkpoints, link: str) -> tuple[str, str | None]:
    query = "SELECT state, reason FROM hub.pr_link_state WHERE wg_id = %s AND tag = %s"
    [found] = checkpoints.outbox.desk.rows(query, checkpoints.scene.wg, link)
    return found[0], found[1]


def page(checkpoints: Checkpoints, **query: str) -> dict[str, Any]:
    status, body = error(checkpoints.scene.reader.browser.get(path(checkpoints), params=query))
    assert status == 200, body
    return body


def tags(body: dict[str, Any]) -> list[str]:
    return [row["tag"] for row in body["items"]]


def test_the_wrong_stored_links_of_before_are_repaired_by_the_first_pass(checkpoints: Checkpoints) -> None:
    """The four cases of 2026-12-29: a link whose hub row says merged, one whose hub row says closed with the kept
    `conflict` of its watch, one nobody tied and one of a repository the hub does not read. None is in an open list or
    figure; the ended ones take their end on the watch row, so nothing keeps the conflict, and the others are listed as
    unknown with their reason. The rows are those the migration gives: no job has looked at them."""
    task, _session = checkpoints.outbox.session()
    merged, closed, untied, unread, opened = (linked(checkpoints, task, number) for number in range(1, 6))
    now = checkpoints.outbox.hub.clock()
    tied(checkpoints, merged, state="merged", merged_at=now, closed_at=now)
    tied(checkpoints, closed, state="closed", closed_at=now)
    listed, held = tied(checkpoints, unread)
    tied(checkpoints, opened, opened=2 * HOUR)
    # the reader keeps no row of it: the one row of its repository is of another pull request
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET number = 99 WHERE id = %s", held)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", listed)
    for link in (closed, untied):
        watched(checkpoints, link, "conflict")
    close(checkpoints, task)
    assert {state_of(checkpoints, link) for link in (merged, closed, untied, unread, opened)} == {
        ("unknown", "not_tied")
    }

    assert link_pass(checkpoints) == 5
    assert [state_of(checkpoints, link) for link in (merged, closed, untied, unread, opened)] == [
        ("ended", "merged"),
        ("ended", "closed"),
        ("unknown", "not_tied"),
        ("unknown", "not_core"),
        ("open", None),
    ]
    listing = page(checkpoints, state="open", total="true")
    assert (tags(listing), listing["total"]) == ([opened], 1)
    assert listing["counts"] == {
        **{"open": 1, "conflict": 0, "untold": 0, "waiting": 0, "stale": 0, "unknown": 2, "obligation": 0},
        "unknown_reasons": {**NO_REASONS, "not_tied": 1, "not_core": 1},
    }
    unknown = page(checkpoints, state="unknown", total="true")
    assert {(row["tag"], row["state"], row["state_reason"]) for row in unknown["items"]} == {
        (untied, "unknown", "not_tied"),
        (unread, "unknown", "not_core"),
    }
    assert unknown["total"] == 2
    for reason, link in (("not_tied", untied), ("not_core", unread)):
        one = page(checkpoints, state="unknown", reason=reason, total="true")
        assert (tags(one), one["total"]) == ([link], 1)
    # settled: the watch row says the end, the conflict is gone; the unknown link's stays as the device left it
    kept = "SELECT tag, state, conflict_key IS NULL, conflict_since IS NULL FROM hub.pr_link_watch WHERE wg_id = %s"
    assert set(checkpoints.outbox.desk.rows(kept, checkpoints.scene.wg)) == {
        (merged, "merged", True, True),
        (closed, "closed", True, True),
        (untied, "conflict", False, False),
    }
    outcomes = "SELECT DISTINCT outcome FROM hub.pr_link WHERE wg_id = %s"
    assert checkpoints.outbox.desk.rows(outcomes, checkpoints.scene.wg) == [(None,)]  # no outcome is booked (ADR-1153)
    assert link_pass(checkpoints) == 0  # nothing changed since


def test_an_open_tasks_ended_link_is_listed_as_ended_and_left_to_its_device(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    link, now = linked(checkpoints, task, 1), checkpoints.outbox.hub.clock()
    tied(checkpoints, link, state="closed", closed_at=now)
    watched(checkpoints, link, "conflict")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "closed")
    listing = page(checkpoints, state="open")
    assert (listing["items"], listing["counts"]["conflict"]) == ([], 0)
    assert checkpoints.outbox.desk.rows("SELECT state FROM hub.pr_link_watch WHERE tag = %s", link) == [("conflict",)]
    # opened again: the next pass finds the ended link on its walk
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET state = 'open', closed_at = NULL")
    link_pass(checkpoints)
    assert tags(page(checkpoints, state="open", kept="conflict")) == [link]


def test_a_request_answers_the_stored_rows_and_figures_as_they_stand(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101: every state, age class, figure, person and total is the stored value, changed here behind the
    job's back to one no link gives - and no answer follows from the links or the clock."""
    task, _session = checkpoints.outbox.session()
    link, scene, desk = linked(checkpoints, task, 1, age=23.9 * HOUR), checkpoints.scene, checkpoints.outbox.desk
    stored_states(checkpoints)
    row = page(checkpoints, state="open")["items"][0]
    assert (row["state"], row["state_reason"], row["age"], row["stale"]) == ("open", None, None, False)
    # the hub's time goes past the bound of 24 hours: without a pass nothing is older
    checkpoints.outbox.hub.clock.advance(0.2 * HOUR)
    assert page(checkpoints, state="open")["items"][0]["age"] is None
    assert page(checkpoints, state="open", age="24h")["items"] == []
    opened = checkpoints.outbox.hub.clock() - timedelta(minutes=3)
    for hours, name in ((24, "24h"), (72, "3d"), (168, "7d")):
        desk.execute("UPDATE hub.pr_link_state SET age_hours = %s, opened_at = %s", hours, opened)
        row = page(checkpoints, state="open", age=name)["items"][0]
        assert (row["age"], row["stale"], row["opened_at"]) == (name, True, format_time(opened))
        assert row["created_at"] == row["opened_at"]

    everybody, person = str(store.NOBODY), scene.reader.id
    figures = ("open", "conflict", "untold", "waiting", "unknown", "obligation", *NO_REASONS)
    others = ("checking", "clean", "unread", "merging", "stopped", "people")
    value = 100
    kept: dict[tuple[str, int, str], int] = {}
    for who in (everybody, person):
        for hours in (0, 24, 72, 168):
            for figure in (*figures, *others):
                value += 1
                kept[(who, hours, figure)] = value
                desk.execute(
                    "INSERT INTO hub.pr_link_figure AS f (wg_id, person_id, age_hours, figure, links)"
                    " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (wg_id, person_id, age_hours, figure)"
                    " DO UPDATE SET links = EXCLUDED.links",
                    scene.wg,
                    who,
                    hours,
                    figure,
                    value,
                )
    for who, chosen in ((everybody, {}), (person, {"person": person})):
        for hours, older in ((0, ""), (24, "24h"), (72, "3d"), (168, "7d")):
            query = {**chosen, **({"age": older} if older else {}), "total": "true"}
            first = page(checkpoints, state="open", **query)

            def of(figure: str, at: int = hours, whose: str = who) -> int:
                return kept[(whose, at, figure)]

            assert first["counts"] == {
                **{figure: of(figure) for figure in ("open", "conflict", "untold", "waiting", "unknown", "obligation")},
                "stale": of("open", max(hours, 24)),
                "unknown_reasons": {reason: of(reason) for reason in NO_REASONS},
            }
            assert first["total"] == of("open")
            for state in ("conflict", "untold", "checking", "clean"):
                assert page(checkpoints, state="open", kept=state, **query)["total"] == of(state)
            assert page(checkpoints, state="open", kept="unknown", **query)["total"] == of("unread")
            for state in ("waiting", "merging", "stopped"):
                assert page(checkpoints, state="open", auto=state, **query)["total"] == of(state)
            assert page(checkpoints, state="open", kept="clean", auto="waiting", **query)["total"] is None
            assert page(checkpoints, state="unknown", **query)["total"] == of("unknown")
            for reason in NO_REASONS:
                assert page(checkpoints, state="unknown", reason=reason, **query)["total"] == of(reason)
            assert page(checkpoints, state="obligation", **query)["total"] == of("obligation")
            short = page(checkpoints, state="open", people="50", **query)
            mine = {row["person_id"]: row for row in short["open_people"]}[person]
            assert mine == {
                "person_id": person,
                "count": of("open", hours, person),
                "stale": of("open", max(hours, 24), person),
            }
            stale = {row["person_id"]: row["count"] for row in short["stale_people"]}
            assert stale[person] == of("open", max(hours, 24), person)
            if who == everybody:
                assert short["open_people_total"] == of("people")
                assert short["stale_people_total"] == of("people", max(hours, 24))
    # the state itself, in the list and in the read of the one link
    desk.execute("UPDATE hub.pr_link_state SET state = 'unknown', reason = 'read_failed', age_hours = 72")
    assert page(checkpoints, state="open")["items"] == []
    status, one = error(scene.reader.browser.get(f"{path(checkpoints)}/1/{link}"))
    assert status == 200
    for row in (page(checkpoints, state="unknown")["items"][0], one):
        assert (row["state"], row["state_reason"], row["age"], row["stale"]) == ("unknown", "read_failed", "3d", False)


def test_the_figures_follow_a_change_of_state_person_and_age(checkpoints: Checkpoints) -> None:
    """A pass moves a link's figures with it: to another person, over an age bound as the hub's time goes on, and to
    nothing once it ended; the figure of nobody's links falls to 0 and its row stays."""
    task, _session = checkpoints.outbox.session()
    link, scene, desk = linked(checkpoints, task, 1, age=23 * HOUR), checkpoints.scene, checkpoints.outbox.desk
    stored_states(checkpoints)

    def figure(person: Any, hours: int) -> int:
        with checkpoints.outbox.hub.pool.connection() as connection:
            return store._figures(connection, UUID(scene.wg), UUID(str(person)), hours).get("open", 0)

    before = page(checkpoints, state="open")["items"][0]["person_id"]
    assert [figure(before, hours) for hours in (0, 24, 72, 168)] == [1, 0, 0, 0]
    other = scene.reader.id if before != scene.reader.id else scene.writer.id
    assert put_person(checkpoints, link, other)[0] == 200
    link_pass(checkpoints)
    assert (figure(before, 0), figure(other, 0), figure(store.NOBODY, 0)) == (0, 1, 1)
    # an hour past each bound: 25 hours, 73 hours and 169 hours old
    for further, expected in ((2, [1, 1, 0, 0]), (48, [1, 1, 1, 0]), (96, [1, 1, 1, 1])):
        checkpoints.outbox.hub.clock.advance(further * HOUR)
        link_pass(checkpoints)
        assert [figure(other, hours) for hours in (0, 24, 72, 168)] == expected
        assert [figure(store.NOBODY, hours) for hours in (0, 24, 72, 168)] == expected
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed'")
    link_pass(checkpoints)
    assert (figure(other, 0), figure(store.NOBODY, 0)) == (0, 0)
    assert desk.rows("SELECT count(*) FROM hub.pr_link_figure WHERE links > 0")[0][0] == 0
    assert desk.rows("SELECT count(*) FROM hub.pr_link_figure")[0][0] > 0


def test_waiting_counts_only_what_the_hub_can_act_on(checkpoints: Checkpoints) -> None:
    """A link the hub merges once its checks pass counts; one held because the facts are missing, one of a repository
    outside the coordination and - without a merge account - every link do not."""
    task, _session = checkpoints.outbox.session()
    checks, untied, unread, outside, silent = (linked(checkpoints, task, number) for number in range(1, 6))
    for link in (checks, untied, unread, silent):
        tied(checkpoints, link)
    listed, _held = tied(checkpoints, outside)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", listed)
    for link, reason in ((checks, "checks"), (untied, "not_tied"), (unread, "not_read_yet"), (outside, "checks")):
        auto_state(checkpoints, link, "waiting", reason)
    link_pass(checkpoints)
    without = page(checkpoints, state="open")
    assert (without["counts"]["open"], without["counts"]["waiting"]) == (5, 0)
    merge_account(checkpoints)
    link_pass(checkpoints)
    waiting = page(checkpoints, state="open", auto="waiting", total="true")
    assert (tags(waiting), waiting["total"], waiting["counts"]["waiting"]) == ([checks], 1, 1)
    # the workgroup's switch off: the hub acts on nothing
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_release SET enabled = false")
    link_pass(checkpoints)
    assert page(checkpoints, state="open")["counts"]["waiting"] == 0


def test_another_pass_that_runs_is_not_waited_for(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> None:
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    tied(checkpoints, link)
    owner.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
    assert link_pass(checkpoints) == 0
    assert state_of(checkpoints, link) == ("unknown", "not_tied")
    owner.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))
    assert link_pass(checkpoints) == 1


def test_a_failed_workgroup_is_logged_and_the_pass_goes_on(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    tied(checkpoints, link)

    def refresh(connection: Any, *_: Any) -> Any:
        connection.execute("SELECT 1 / 0")

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR, logger="agent_hub.contexts"):
        patched.setattr(linkstates, "refresh", refresh)
        assert link_pass(checkpoints) == 0
    messages = [record.getMessage() for record in caplog.records]
    assert messages == [f"{linkstates.JOB} workgroup {checkpoints.scene.wg} failed"]
    # the lock was given back and the connection is usable: the next pass does the work
    assert link_pass(checkpoints) == 1


def test_the_walk_goes_over_the_ended_links_in_pieces(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass looks at the live links and `WALK` others from where the last one stopped, so an ended link opened again
    is found after some passes, and the walk begins anew at its end; batches hold whole pull requests."""
    task, _session = checkpoints.outbox.session()
    for number in range(1, 4):
        linked(checkpoints, task, number)
    stored_states(checkpoints)
    desk = checkpoints.outbox.desk
    links = [row[0] for row in desk.rows("SELECT tag FROM hub.pr_link_state ORDER BY wg_id, epoch, tag")]
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed'")
    link_pass(checkpoints)
    assert {state_of(checkpoints, link) for link in links} == {("ended", "closed")}
    desk.execute("UPDATE hub.pr_link_pull SET state = 'open'")
    monkeypatch.setattr(linkstates, "WALK", 1)
    job, context = LinkStates(), job_context(checkpoints)
    for reopened in range(1, 4):
        assert job(context) == 1
        found = [state_of(checkpoints, link)[0] for link in links]
        assert found == ["open"] * reopened + ["ended"] * (3 - reopened)
    assert job(context) == 0  # behind the last link
    assert job._after is None
    monkeypatch.setattr(linkstates, "BATCH", 2)
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = ANY(%s)", links[0], links[1:])
    wg = UUID(checkpoints.scene.wg)
    with checkpoints.outbox.hub.pool.connection() as connection:
        single = linked(checkpoints, task, 9)
        batches = list(linkstates._batches(connection, wg, [(1, links[0]), (1, single)]))
    assert sorted(map(sorted, batches)) == sorted([[(1, link) for link in links], [(1, single)]])


def test_a_members_change_wakes_the_job(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    task, _session = checkpoints.outbox.session()
    assert put_person(checkpoints, linked(checkpoints, task, 1), checkpoints.scene.writer.id)[0] == 200
    assert woken == [linkstates.JOB]


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"state": "ended"}, "/state"),
        ({"state": "unknown", "reason": "merged"}, "/reason"),
        ({"state": "open", "reason": "not_tied"}, "/reason"),
        ({"reason": "not_tied"}, "/reason"),
        ({"state": "unknown", "sort": "need"}, "/sort"),
        ({"state": "unknown", "kept": "clean"}, "/kept"),
        ({"state": "unknown", "auto": "waiting"}, "/auto"),
        ({"state": "unknown", "people": "5"}, "/people"),
    ],
)
def test_a_filter_of_another_list_is_refused_at_its_name(
    checkpoints: Checkpoints, query: dict[str, str], pointer: str
) -> None:
    found = checkpoints.scene.reader.browser.get(path(checkpoints), params=query, extensions={"contract": False})
    assert error(found) == (400, {"error": "request_invalid", "detail": {"pointers": [pointer]}})
