"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, KONZEPT E-101): the stored state of each linked pull request
and the stored figures of a workgroup's links (`agent_hub.contexts.linkstates`) - its rules on facts alone, the job
against a real database, and that the lists answer the stored rows as they stand."""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import holding
from agent_hub.contexts import jobs, linkstates, store, watch
from agent_hub.contexts.linkstates import Fact, LinkStates, age_class, rows_of
from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.pulls import linked as linked_pulls
from agent_hub.pulls.linked import from_delivery
from agent_hub.stream import publish
from tests.platform.hub.commit_waits import watched_pool
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import (
    NO_AUTO_MERGE,
    NO_REASONS,
    Checkpoints,
    auto_state,
    error,
    held_open,
    job_context,
    link_pass,
    merge_account,
    stored_states,
    tied,
)
from tests.platform.hub.contexts.test_pr_stale_people import linked, path, put_person
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.support import Seed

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
    acts=False,
    obligated=False,
    repo_id=None,
    number=None,
)
"""A link nobody named to the hub."""
CORE = replace(FACT, tied=True, listed=True, readable=True, core="open", core_at=NOW, opened_at=NOW - timedelta(days=4))
"""A link tied to an open pull request of the hub's reader."""
NAMED = replace(FACT, named=True, read="open", read_at=NOW)
"""A link whose pull request the hub read itself."""
READERS = {
    "current": (True, True, True),
    "read_failure": (True, True, False),
    "read_error": (True, False, False),
    "unlisted": (False, True, False),
}
"""The states of a repository's reader, each with `Fact.listed`, `Fact.readable` and `Fact.current` of a pull request it
has a row of. The reader's row of `current` alone decides; in a short failure it says what it said, and a newer own read
counts against it."""
EARLIER, LATER = NOW - timedelta(minutes=5), NOW + timedelta(minutes=5)


@pytest.fixture(autouse=True)
def nothing_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """No link another test of this process left to the next pass."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "MARKED", linkstates.Asked())


def shown(*links: Fact) -> tuple[str, str | None]:
    """The state and reason of the pull request of `links`, which every row of it carries."""
    found = {(row.state, row.reason) for row in rows_of(links, {}, NOW)}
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
        # whichever source it is from, the newest successful evidence counts, of the same moment the end
        (replace(CORE, core="closed", read="open", read_at=LATER), ("open", None)),
        (replace(CORE, core="closed", read="open", read_at=NOW), ("ended", "closed")),
        (replace(CORE, read="closed", read_at=LATER), ("ended", "closed")),
        (replace(CORE, read="closed", read_at=NOW), ("ended", "closed")),
        (replace(CORE, read="closed", read_at=EARLIER), ("open", None)),
        (replace(NAMED, read="closed"), ("ended", "closed")),
        # a read that failed since takes nothing from an end read before, which keeps the time of its own read
        (replace(CORE, read="closed", read_at=LATER, read_error="failed"), ("ended", "closed")),
        (replace(CORE, read="closed", read_at=EARLIER, read_error="failed"), ("open", None)),
        (replace(NAMED, read="closed", read_error="failed"), ("ended", "closed")),
        # the reader's row alone decides while it is current, and a state of before GitHub's last change is none
        (replace(CORE, current=True, read="closed", read_at=LATER), ("open", None)),
        (replace(CORE, current=True, core="closed", read="open", read_at=LATER), ("ended", "closed")),
        (replace(CORE, outdated=True, read="closed", read_at=LATER), ("open", None)),
        (replace(CORE, outdated=True, core="closed", read="open", read_at=LATER), ("ended", "closed")),
        # a merge the hub read itself is never masked by the reader's row that still says open
        (replace(CORE, read="merged", read_at=LATER), ("ended", "merged")),
        (replace(CORE, read="merged", read_at=EARLIER), ("ended", "merged")),
        (replace(CORE, read="merged", read_at=LATER, read_error="failed"), ("ended", "merged")),
        (replace(CORE, current=True, outdated=True, read="merged", read_at=EARLIER), ("ended", "merged")),
        # what a device reported: a merge is final, a close only while the hub read nothing newer
        (replace(FACT, outcome="merged", outcome_seen_at=EARLIER), ("ended", "merged")),
        (replace(FACT, outcome="closed", outcome_seen_at=EARLIER), ("ended", "closed")),
        (replace(FACT, watch="closed", watch_at=EARLIER), ("ended", "closed")),
        (replace(CORE, outcome="merged", outcome_seen_at=EARLIER), ("ended", "merged")),
        (replace(CORE, outcome="closed", outcome_seen_at=EARLIER), ("open", None)),
        (replace(CORE, outcome="closed", outcome_seen_at=LATER), ("ended", "closed")),
        (replace(CORE, watch="closed", watch_at=LATER), ("ended", "closed")),
        # only a read known to be later than the close opens it again: none without a time, none of the same moment
        (replace(CORE, core_at=None, outcome="closed", outcome_seen_at=LATER), ("ended", "closed")),
        (replace(CORE, outcome="closed", outcome_seen_at=NOW), ("ended", "closed")),
        (replace(NAMED, watch="closed", watch_at=NOW), ("ended", "closed")),
        # the outcome and the watch each say when the link was closed, and the newer one counts
        (replace(CORE, outcome="closed", outcome_seen_at=EARLIER, watch="closed", watch_at=LATER), ("ended", "closed")),
        (replace(CORE, outcome="closed", outcome_seen_at=LATER, watch="closed", watch_at=EARLIER), ("ended", "closed")),
        (replace(CORE, outcome="closed", outcome_seen_at=EARLIER, watch="closed", watch_at=NOW), ("ended", "closed")),
        (replace(CORE, outcome="closed", outcome_seen_at=EARLIER, watch="closed", watch_at=EARLIER), ("open", None)),
        # of two rows of the hub read at the same moment the end counts
        (replace(CORE, readable=False, core="closed", read="open", read_at=NOW), ("ended", "closed")),
        # a merge the watch kept is final behind an outcome `closed` as well, whatever the hub read later
        (replace(FACT, outcome="closed", outcome_seen_at=NOW, watch="merged", watch_at=EARLIER), ("ended", "merged")),
        (replace(CORE, outcome="closed", outcome_seen_at=EARLIER, watch="merged"), ("ended", "merged")),
        (replace(NAMED, outcome="closed", outcome_seen_at=EARLIER, watch="merged"), ("ended", "merged")),
        # the row the hub keeps outside the core repositories (ADR-4675): also one GitHub never answered is open
        (replace(FACT, named=True, covered="open"), ("open", None)),
        (replace(FACT, named=True, covered="merged", covered_at=NOW), ("ended", "merged")),
        (replace(NAMED, covered="closed", covered_at=LATER), ("ended", "closed")),
        (replace(NAMED, read="closed", covered="open", covered_at=EARLIER), ("ended", "closed")),
        (replace(FACT, named=True, covered="open", outcome="closed", outcome_seen_at=NOW), ("ended", "closed")),
    ],
)
def test_the_state_of_a_link_and_its_reason(fact: Fact, expected: tuple[str, str | None]) -> None:
    assert shown(fact) == expected


def test_the_links_of_one_pull_request_have_one_state_and_one_of_them_counts() -> None:
    """The newest thing the hub holds decides for the pull request; a link that goes on keeps a reported close from
    ending it, while the closed link itself has ended, the best tied link names why the state is unknown, and the
    counted link is one that goes on, a watched one first, then the newest."""
    second = replace(FACT, tag="b", created_at=NOW - timedelta(hours=2))
    assert shown(CORE, second) == ("open", None)
    assert shown(
        replace(CORE, core="closed", core_at=EARLIER), replace(second, named=True, read="open", read_at=NOW)
    ) == (
        "open",
        None,
    )
    # a merge held of one link is not hidden by a newer row of another that says open
    merged = replace(CORE, core="merged", core_at=EARLIER)
    assert shown(merged, replace(CORE, tag="b", core_at=LATER)) == ("ended", "merged")
    assert shown(replace(NAMED, read="merged", read_at=EARLIER), replace(CORE, tag="b")) == ("ended", "merged")
    ended = replace(second, outcome="closed", outcome_seen_at=LATER)
    for closed in (ended, replace(ended, outcome_seen_at=EARLIER)):  # also where the hub read it as open since
        for link, state in ((CORE, ("open", None)), (FACT, ("unknown", "not_tied"))):
            rows = rows_of([link, closed], {}, NOW)
            assert [(row.state, row.reason) for row in rows] == [state, ("ended", "closed")]
            assert [(row.counted, row.stale) for row in rows] == [(True, link is CORE), (False, False)]
    assert shown(replace(FACT, outcome="closed", outcome_seen_at=NOW), ended) == ("ended", "closed")
    assert shown(FACT, replace(second, outcome="merged", outcome_seen_at=NOW)) == ("ended", "merged")
    assert shown(FACT, replace(second, tied=True, listed=True, readable=True)) == ("unknown", "not_read_yet")

    def counted(*links: Fact) -> list[str]:
        return [row.tag for row in rows_of(links, {}, NOW) if row.counted]

    assert counted(FACT, second) == ["b"]
    assert counted(replace(FACT, worked=True), second) == ["a"]
    assert counted(FACT, replace(ended, worked=True)) == ["a"]


def test_the_age_counts_from_githubs_opening_else_from_the_oldest_link_that_goes_on() -> None:
    old = replace(FACT, tag="b", created_at=NOW - timedelta(days=9), outcome="closed", outcome_seen_at=EARLIER)
    young = replace(FACT, tag="c", created_at=NOW - timedelta(hours=1))
    assert {row.opened_at for row in rows_of([CORE, young], {}, NOW)} == {CORE.opened_at}
    assert {row.opened_at for row in rows_of([FACT, old, young], {}, NOW)} == {FACT.created_at}
    assert {row.opened_at for row in rows_of([old], {}, NOW)} == {old.created_at}


@pytest.mark.parametrize("bound", [24, 72, 168])
def test_an_age_class_begins_after_its_bound(bound: int) -> None:
    before = {24: 0, 72: 24, 168: 72}[bound]
    exactly = NOW - timedelta(hours=bound)
    assert age_class(exactly, NOW) == before
    assert age_class(exactly - timedelta(microseconds=1), NOW) == bound


def test_only_the_counted_open_link_has_facts_of_its_watch_and_its_place_in_the_order() -> None:
    """The order `need`: a conflict, a link past the bound, a stopped auto-merge, a state not known yet or a link no
    client can open, then the clean ones. Each follows from what the row shows, which every row stores."""

    def shows(
        kept: str | None = None, auto: str | None = None, *, untold: bool = False, reason: str = "checks"
    ) -> dict[str, Any]:
        return {
            "watch": None if kept is None else {"state": kept},
            "untold": {"reason": "keeper"} if untold else None,
            "auto_merge": {"state": auto, "reason": reason},
        }

    def one(fact: Fact, seen: dict[str, Any]) -> tuple[str | None, bool, str | None, int]:
        [row] = rows_of([fact], {fact.key: seen}, NOW)
        assert json.loads(str(row.shown)) == seen
        return row.kept, row.untold, row.auto, row.rank

    acts = replace(CORE, acts=True)
    assert one(CORE, shows("conflict", untold=True)) == ("conflict", True, None, 0)
    assert one(CORE, shows("clean", "stopped", untold=True)) == ("clean", True, "stopped", 1)
    assert one(CORE, shows("clean", "stopped")) == ("clean", False, "stopped", 2)
    assert one(CORE, shows("checking")) == ("checking", False, None, 3)
    assert one(CORE, shows()) == ("unknown", False, None, 3)
    assert one(replace(CORE, sealed=False), shows("clean")) == ("clean", False, None, 3)
    assert one(CORE, shows("clean", "merging")) == ("clean", False, "merging", 4)
    # `waiting` counts only where the hub acts and knows what it waits for
    assert one(acts, shows("clean", "waiting")) == ("clean", False, "waiting", 4)
    assert one(CORE, shows("clean", "waiting")) == ("clean", False, None, 4)
    assert one(acts, shows("clean", "waiting", reason="not_read_yet")) == ("clean", False, None, 4)
    # an ended or unknown link has none, whatever its watch row keeps
    held = shows("conflict", "waiting", untold=True)
    assert one(replace(acts, core="closed"), held) == (None, False, None, 5)
    assert one(replace(FACT, acts=True), held) == (None, False, None, 5)
    # a link that does not count for its pull request has none either
    other = replace(FACT, tag="b", worked=True)
    by_tag = {row.tag: row for row in rows_of([CORE, other], {CORE.key: shows("conflict")}, NOW)}
    assert (by_tag["a"].counted, by_tag["a"].kept, by_tag["b"].kept) == (False, None, "unknown")


def test_only_an_open_pull_request_from_a_fork_says_so() -> None:
    """contracts/changes/PR-LINK-FORK.md: `fork` is on each open link of the pull request, and on no other row."""
    forked = replace(CORE, fork=True, pull="R#1")
    beside = replace(FACT, tag="b")

    def says(*links: Fact) -> list[bool | None]:
        return [json.loads(str(row.shown)).get("fork") for row in rows_of(links, {}, NOW)]

    assert says(forked) == [True]
    assert says(forked, beside) == [True, True]
    assert says(CORE) == [None]
    assert says(replace(forked, core="closed")) == [None]
    assert says(replace(forked, core="merged")) == [None]
    assert says(replace(forked, listed=False)) == [None]
    # a link that has ended for itself, and a fork of another pull request, found by the name of a link alone
    assert says(forked, replace(beside, outcome="closed", outcome_seen_at=LATER)) == [True, None]
    assert says(replace(CORE, pull="R#1"), replace(NAMED, tag="b", fork=True, pull="R#2")) == [None, None]
    # links tied to two pull requests: only the one from a fork is marked, and a link without a name shows neither
    here = replace(CORE, tag="b", pull="R#2")
    assert says(forked, here) == [True, None]
    assert says(forked, here, replace(FACT, tag="c")) == [True, None, None]
    assert says(CORE, replace(forked, tag="b", pull=None)) == [True, True]  # one pull request without a name


# --- the job against the database ------------------------------------------------------------------------------------


def read_as(checkpoints: Checkpoints, listed: str, *, fork: bool) -> None:
    """The facts the hub's reader built of the pull request of the repository `listed`."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
        " built_at, source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, %s, true, now(),"
        " now() FROM hub.core_pull p WHERE p.repo_id = %s",
        Jsonb({"fork": fork}),
        listed,
    )


def test_the_list_says_that_a_pull_request_is_from_a_fork(checkpoints: Checkpoints) -> None:
    """The facts of the hub's reader decide, only for a repository the platform coordinates; the read of one link says
    the same as the list."""
    task, _session = checkpoints.outbox.session()
    links = [linked(checkpoints, task, number) for number in range(1, 5)]
    desk = checkpoints.outbox.desk
    for link, fork, coordinated in zip(links, (True, False, True, None), (True, True, False, True), strict=True):
        listed, _held = tied(checkpoints, link)
        desk.execute("UPDATE hub.core_repo SET coordinated = %s WHERE id = %s", coordinated, listed)
        if fork is not None:
            read_as(checkpoints, listed, fork=fork)
    link_pass(checkpoints)
    rows = {row["tag"]: row for row in page(checkpoints, state="open")["items"]}
    assert [rows[link].get("fork") for link in links] == [True, None, None, None]
    status, one = error(checkpoints.scene.reader.browser.get(f"{path(checkpoints)}/1/{links[0]}"))
    assert (status, one["fork"]) == (200, True)
    # the branch is in the repository now (another pull request of it): the next pass takes the hint back
    desk.execute("UPDATE hub.core_pull_facts SET facts = %s", Jsonb({"fork": False}))
    link_pass(checkpoints)
    assert [row.get("fork") for row in page(checkpoints, state="open")["items"]] == [None] * 4


def test_the_list_names_who_holds_a_link_as_the_read_of_it_does(checkpoints: Checkpoints) -> None:
    """The pass stores what holds a link with its row (`automerge.holding`), so the list and the read of one link say
    the same; the next pass takes it back with the setting."""
    task, _session = checkpoints.outbox.session()
    links = [linked(checkpoints, task, number) for number in (1, 2)]
    for link in links:
        tied(checkpoints, link)
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer.id
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, set_via)"
        " VALUES (%s, 1, %s, 'off', '{}', %s, now(), 'session')",
        desk.wg,
        links[0],
        writer,
    )
    link_pass(checkpoints)
    rows = {row["tag"]: row.get("auto_merge_held") for row in page(checkpoints, state="open")["items"]}
    assert rows[links[1]] is None
    found = rows[links[0]]
    assert (found["kind"], found["link"], found["by"], found["via"]) == ("off", "own", writer, "session")
    status, one = error(checkpoints.scene.reader.browser.get(f"{path(checkpoints)}/1/{links[0]}"))
    assert (status, one["auto_merge_held"]) == (200, found)
    desk.execute("UPDATE hub.pr_link_auto_merge SET setting = 'inherit'")
    link_pass(checkpoints)
    assert [row.get("auto_merge_held") for row in page(checkpoints, state="open")["items"]] == [None, None]


def test_a_request_leaves_who_holds_a_link_to_the_pass_it_wakes(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No request runs the two statements of `automerge.holding`, which read every link of the pull request in every
    workgroup: here each of them fails. A request keeps the stored holder while the link's auto-merge is the same, and
    leaves it out after a change of the setting; the pass stores it and tells the readers."""
    task, _session = checkpoints.outbox.session()
    link, writer = linked(checkpoints, task, 1), checkpoints.scene.writer
    listed, _pull = tied(checkpoints, link)
    link_pass(checkpoints)

    def held() -> Any:
        [row] = page(checkpoints, state="open")["items"]
        return row["auto_merge"]["setting"], row.get("auto_merge_held")

    def passed() -> int:
        """The frames `pr_links` of the next pass."""
        published.clear()
        link_pass(checkpoints)
        return sum(entry.frame == linkstates.FRAME for entry in published.items())

    def put(setting: str) -> None:
        answer = error(writer.browser.put(f"{path(checkpoints)}/1/{link}/auto-merge", json={"setting": setting}))
        assert answer[0] == 200, answer

    with monkeypatch.context() as requests:
        for statement in ("_HOLDERS", "_CLOSED"):
            requests.setattr(holding, statement, "no statement of a request")
        put("off")
        assert held() == ("off", None)  # stored by the request, without who holds it
    assert passed() == 1
    setting, found = held()
    assert (setting, found["link"], found["by"], found["via"]) == ("off", "own", writer.id, "person")
    with monkeypatch.context() as requests:
        for statement in ("_HOLDERS", "_CLOSED"):
            requests.setattr(holding, statement, "no statement of a request")
        assert put_person(checkpoints, link, checkpoints.scene.reader.id)[0] == 200
        assert held() == ("off", found)
        put("inherit")
        assert held() == ("inherit", None)
    put("off")
    passed()
    assert held()[1] is not None
    # the hub reads the pull request as merged: the ended link names nothing that holds it
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = now(), closed_at = now() WHERE repo_id = %s", listed
    )
    link_pass(checkpoints)
    status, one = error(checkpoints.scene.reader.browser.get(f"{path(checkpoints)}/1/{link}"))
    assert (status, one["state"], "auto_merge_held" in one) == (200, "ended", False)


def test_a_link_of_a_closed_task_keeps_its_line_through_a_request(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    tied(checkpoints, link)
    checkpoints.outbox.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    link_pass(checkpoints)
    [before] = page(checkpoints, state="open")["items"]
    assert before["auto_merge_held"]["kind"] == "task_closed"
    monkeypatch.setattr(holding, "_CLOSED", "no statement of a request")
    assert put_person(checkpoints, link, checkpoints.scene.reader.id)[0] == 200
    [after] = page(checkpoints, state="open")["items"]
    assert after["auto_merge_held"] == before["auto_merge_held"]


def test_an_open_page_learns_once_that_a_pull_request_is_from_a_fork(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """The pass that stores the mark first sends the link's `pr_watch` frame with `fork`; a later pass, and the pass of
    a link without the mark, send none."""
    task, _session = checkpoints.outbox.session()
    forked, plain = (linked(checkpoints, task, number) for number in (1, 2))
    repos = [tied(checkpoints, link)[0] for link in (forked, plain)]
    link_pass(checkpoints)

    def frames() -> list[dict[str, Any]]:
        found = [dict(entry.data) for entry in published.items() if entry.frame == watch.FRAME]
        published.clear()
        return found

    frames()
    for listed, fork in zip(repos, (True, False), strict=True):
        read_as(checkpoints, listed, fork=fork)
    link_pass(checkpoints)
    wg = str(checkpoints.scene.wg)
    [row] = [row for row in page(checkpoints, state="open")["items"] if row["tag"] == forked]
    assert row["fork"] is True
    shown = {"watch": row["watch"], "untold": row["untold"]}
    assert frames() == [{"wg_id": wg, "epoch": 1, "tag": forked, **shown, "fork": True}]
    link_pass(checkpoints)
    assert frames() == []


@pytest.mark.parametrize("kept", [True, False], ids=["committed", "taken back"])
def test_the_pass_after_a_request_that_stored_the_mark_sends_its_frame(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, kept: bool
) -> None:
    """A request can store the mark before the pass does (`renew`). The next pass then sends the frame, once; for a
    mark the request took back with its transaction it sends the one of its own store."""
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    listed, _held = tied(checkpoints, link)
    link_pass(checkpoints)
    read_as(checkpoints, listed, fork=True)
    published.clear()
    wg, now = UUID(checkpoints.scene.wg), checkpoints.outbox.hub.clock()
    with checkpoints.outbox.hub.pool.connection() as own, own.transaction(force_rollback=not kept):
        linkstates.hold(own, wg)
        assert linkstates.renew(own, wg, [(1, link)], now=now, online=90) == {(1, link)}
    assert [row.get("fork") for row in page(checkpoints, state="open")["items"]] == [True if kept else None]

    def forks() -> list[Any]:
        sent = [entry.data for entry in published.items() if entry.frame == watch.FRAME]
        published.clear()
        return [data["tag"] for data in sent if "fork" in data]

    assert forks() == []
    link_pass(checkpoints)
    assert forks() == [link]
    link_pass(checkpoints)
    assert forks() == []


def test_a_failed_pass_leaves_the_marks_of_requests_to_the_next_one(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    listed, _held = tied(checkpoints, link)
    read_as(checkpoints, listed, fork=True)
    link_pass(checkpoints)
    wg = UUID(checkpoints.scene.wg)
    linkstates.MARKED.add(wg, [(1, link)])  # as `renew` leaves it once the stored row says `fork`

    def refresh(*_: Any, **_named: Any) -> Any:
        raise psycopg.OperationalError

    monkeypatch.setattr(linkstates, "refresh", refresh)
    link_pass(checkpoints)
    assert linkstates.MARKED.take() == {wg: [(1, link)]}


def test_a_mark_the_pass_itself_takes_off_the_row_sends_no_frame(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """A request left the mark to the pass, and the branch is in the repository by then: the pass stores the row
    without it first, so no open page learns of a fork that is none any more."""
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    listed, _held = tied(checkpoints, link)
    read_as(checkpoints, listed, fork=True)
    link_pass(checkpoints)
    published.clear()
    linkstates.MARKED.add(UUID(checkpoints.scene.wg), [(1, link)])
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET facts = %s", Jsonb({"fork": False}))
    link_pass(checkpoints)
    assert [row.get("fork") for row in page(checkpoints, state="open")["items"]] == [None]
    assert [entry.data for entry in published.items() if entry.frame == watch.FRAME and "fork" in entry.data] == []
    assert linkstates.MARKED.take() == {}


def test_a_mark_a_request_takes_off_right_before_the_frames_sends_none(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass stored the mark and is about to send its frame when a request stores the row without it: the frames
    read the marks themselves, so no open page learns of a fork that is none any more."""
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    listed, _held = tied(checkpoints, link)
    link_pass(checkpoints)
    read_as(checkpoints, listed, fork=True)
    published.clear()
    wg, now = UUID(checkpoints.scene.wg), checkpoints.outbox.hub.clock()
    send = linkstates.LinkStates._frames
    marked = []

    def frames(self: Any, context: Any, links: Any, at: Any, *, fork: bool = False) -> None:
        marked.append(fork)
        checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET facts = %s", Jsonb({"fork": False}))
        with checkpoints.outbox.hub.pool.connection() as own, own.transaction():
            linkstates.hold(own, wg)
            linkstates.renew(own, wg, [(1, link)], now=now, online=90)
        send(self, context, links, at, fork=fork)

    monkeypatch.setattr(linkstates.LinkStates, "_frames", frames)
    link_pass(checkpoints)
    assert marked == [True]
    assert [row.get("fork") for row in page(checkpoints, state="open")["items"]] == [None]
    assert [entry.data for entry in published.items() if entry.frame == watch.FRAME and "fork" in entry.data] == []
    assert linkstates.MARKED.take() == {}


def test_a_pass_that_fails_before_its_frames_leaves_its_own_marks_to_the_next_one(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark is stored and no later pass stores it first again: the next pass sends the frame all the same, once."""
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    listed, _held = tied(checkpoints, link)
    link_pass(checkpoints)
    read_as(checkpoints, listed, fork=True)
    published.clear()

    def forks() -> list[Any]:
        sent = [entry.data for entry in published.items() if entry.frame == watch.FRAME]
        published.clear()
        return [data["tag"] for data in sent if "fork" in data]

    def fails(*_: Any, **_named: Any) -> None:
        raise psycopg.OperationalError

    with monkeypatch.context() as broken:
        broken.setattr(linkstates.LinkStates, "_frames", fails)
        link_pass(checkpoints)
    assert [row.get("fork") for row in page(checkpoints, state="open")["items"]] == [True]
    assert forks() == []
    link_pass(checkpoints)
    assert forks() == [link]
    link_pass(checkpoints)
    assert forks() == []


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
    unknown with their reason. The rows are those the trigger gives a new link: no job has looked at them."""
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


def test_an_open_tasks_link_outside_the_core_repositories_is_in_its_list(checkpoints: Checkpoints) -> None:
    """`pr list --task` answered no link for an open task whose pull request lies in no core repository, although
    `pr show` named the link: the hub reads such a pull request itself only once the task is closed (`pulls.linked`), so
    the state was `unknown` and the list of open links lacked it. Red before ADR-4675."""
    task, _session = checkpoints.outbox.session()
    link, scene, desk = linked(checkpoints, task, 1), checkpoints.scene, checkpoints.outbox.desk
    now = checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " VALUES (%s, 1, %s, %s, 'third-org/free', 165, 'device', %s)",
        scene.wg,
        link,
        scene.org,
        now,
    )
    seed = CoveredSeed(checkpoints.outbox.hub.pool, str(scene.org), now)
    kept = seed.covered("third-org/free", only_created=True, state="not_installed", read_at=None, reconciled_at=None)
    seed.covered_pull(kept, 165, platform=True, read_at=None)
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("open", None)
    assert tags(page(checkpoints, state="open", task=task)) == [link]
    # its merge ends the link, also once nothing else keeps the repository
    desk.execute("UPDATE hub.covered_pull SET state = 'merged', merged_at = %s, changed_at = %s", now, now)
    desk.execute("UPDATE hub.covered_repo SET state = 'retired'")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "merged")
    assert tags(page(checkpoints, state="open", task=task)) == []


def test_an_open_row_nobody_reads_any_more_opens_no_link(checkpoints: Checkpoints) -> None:
    """Kept from a time with an owner webhook, of a pull request the platform did not create (ADR-4675)."""
    task, _session = checkpoints.outbox.session()
    link, scene, desk = linked(checkpoints, task, 1), checkpoints.scene, checkpoints.outbox.desk
    now = checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " VALUES (%s, 1, %s, %s, 'third-org/free', 165, 'device', %s)",
        scene.wg,
        link,
        scene.org,
        now,
    )
    seed = CoveredSeed(checkpoints.outbox.hub.pool, str(scene.org), now)
    seed.covered_pull(seed.covered("third-org/free", only_created=True), 165)
    link_pass(checkpoints)
    assert state_of(checkpoints, link)[0] == "unknown"
    assert tags(page(checkpoints, state="open", task=task)) == []
    # with a webhook again its row is read again
    desk.execute("UPDATE hub.covered_repo SET only_created = false")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("open", None)


@pytest.mark.parametrize("grouped", [False, True], ids=["alone", "beside a link that goes on"])
def test_a_merge_the_watch_kept_stays_final_behind_a_reported_close(checkpoints: Checkpoints, grouped: bool) -> None:
    """A device's outcome `closed` leaves the kept `merged` of the watch as it is (`tasks.completion`). Neither a newer
    row of the hub that says open nor another link of the pull request opens it again: it is in no open figure."""
    task, _session = checkpoints.outbox.session()
    link, desk, now = linked(checkpoints, task, 1), checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    links = [link]
    if grouped:
        links.append(linked(checkpoints, task, 2))
        desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", *links)
    held_open(checkpoints, one=True)
    desk.execute("UPDATE hub.pr_link_pull SET read_at = %s", now)
    watched(checkpoints, link, "merged")
    earlier = now - timedelta(minutes=30)
    outcome = "UPDATE hub.pr_link SET outcome = 'closed', outcome_at = %s, outcome_seen_at = %s WHERE tag = %s"
    desk.execute(outcome, earlier, earlier, link)
    for _pass in range(2):
        link_pass(checkpoints)
        assert {state_of(checkpoints, each) for each in links} == {("ended", "merged")}
        assert agreed(checkpoints) == []
        counts = page(checkpoints, state="open")["counts"]
        assert [counts[name] for name in ("open", "stale", "untold", "conflict", "waiting", "unknown")] == [0] * 6


def test_the_figures_of_a_workgroup_that_is_gone_are_deleted_by_the_next_pass(checkpoints: Checkpoints) -> None:
    """`hub.pr_link_figure` has no foreign key to `hub.wg` (`rebuild-projections`): the pass deletes the figures of a
    workgroup without a row, writes none anew although its links stay, and leaves those of the others."""
    task, _session = checkpoints.outbox.session()
    linked(checkpoints, task, 1)
    stored_states(checkpoints)
    desk, wg, gone = checkpoints.outbox.desk, UUID(checkpoints.scene.wg), uuid4()
    of = "SELECT person_id, age_hours, figure, links FROM hub.pr_link_figure WHERE wg_id = %s ORDER BY 1, 2, 3"
    before = desk.rows(of, wg)
    assert before
    desk.execute(
        "INSERT INTO hub.pr_link_figure SELECT %s, person_id, age_hours, figure, links FROM hub.pr_link_figure", gone
    )
    link_pass(checkpoints)
    assert (desk.rows(of, gone), desk.rows(of, wg)) == ([], before)
    desk.execute("DELETE FROM hub.wg WHERE id = %s", wg)
    linkstates.ASKED.add(wg, desk.rows("SELECT epoch, tag FROM hub.pr_link WHERE wg_id = %s", wg))
    for _pass in range(2):
        link_pass(checkpoints)
        assert desk.rows(of, wg) == []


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


@pytest.mark.parametrize("source", ["core_pull", "pr_link_pull"])
def test_a_pull_request_opened_again_is_open_after_the_next_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """The next pass takes a closed link whose pull request the hub holds as open again, by its reader's row or by the
    hub's own read, wherever its walk over the ended links stands."""
    task, _session = checkpoints.outbox.session()
    link, desk = linked(checkpoints, task, 1), checkpoints.outbox.desk
    if source == "core_pull":
        tied(checkpoints, link)
    else:
        held_open(checkpoints)
    link_pass(checkpoints)
    closed = ", closed_at = now()" if source == "core_pull" else ""
    desk.execute(f"UPDATE hub.{source} SET state = 'closed'{closed}")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "closed")
    desk.execute(f"UPDATE hub.{source} SET state = 'open'{closed and ', closed_at = NULL'}")
    monkeypatch.setattr(linkstates, "_NEXT", f"SELECT * FROM ({linkstates._NEXT}) walk WHERE false")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("open", None)
    assert tags(page(checkpoints, state="open")) == [link]


def named_as_tied(checkpoints: Checkpoints) -> None:
    """The hub's own read (`held_open`) of the pull request each link is tied to (`tied`), by its name, of the state
    GitHub changed last."""
    held_open(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link_pull p SET repo = r.full_name, number = e.number, github_at = c.updated_at"
        " FROM hub.pr_involvement n JOIN hub.core_pull_task e ON e.id = n.id JOIN hub.core_repo r ON r.id = e.repo_id"
        " JOIN hub.core_pull c ON c.repo_id = e.repo_id AND c.number = e.number"
        " WHERE n.wg_id = p.wg_id AND n.epoch = p.epoch AND n.tag = p.tag"
    )


FAILS = "read_failure = 'unavailable', read_failure_at = now()"
READER_STATES = {
    "current": "read_error = NULL",
    "read_failure": FAILS,
    "read_error": "read_error = 'forbidden'",
    "unlisted": "unlisted_at = now()",
}


def test_a_close_only_the_own_read_saw_while_the_reader_fails_ends_the_link(checkpoints: Checkpoints) -> None:
    """A closed task's link without an outcome, its watch closed by the hub at 1, the row of the failing reader open at
    2, the named pull request read as closed at 3. In every pass it is ended and in no open figure; the reader's later
    look, which finds it open, opens it again."""
    task, _session = checkpoints.outbox.session()
    link, desk = linked(checkpoints, task, 1), checkpoints.outbox.desk
    repo, pull = tied(checkpoints, link)
    named_as_tied(checkpoints)
    watched(checkpoints, link, "closed")
    close(checkpoints, task)
    start: datetime = checkpoints.outbox.hub.clock() - timedelta(minutes=10)

    def at(minute: int) -> datetime:
        return start + timedelta(minutes=minute)

    desk.execute("UPDATE hub.pr_link_watch SET checked_at = %s", at(1))
    desk.execute(f"UPDATE hub.core_repo SET reconciled_at = %s, {FAILS} WHERE id = %s", at(0), repo)
    desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE id = %s", at(2), pull)
    # without newer evidence the open row of the failing reader counts on
    desk.execute("UPDATE hub.pr_link_pull SET state = 'open', read_at = %s", at(0))
    link_pass(checkpoints)
    assert (state_of(checkpoints, link), agreed(checkpoints)) == (("open", None), [link])
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed', read_at = %s", at(3))
    for _pass in range(2):
        link_pass(checkpoints)
        assert state_of(checkpoints, link) == ("ended", "closed")
        assert agreed(checkpoints) == []
        counts = page(checkpoints, state="open")["counts"]
        assert [counts[name] for name in ("open", "stale", "untold", "conflict", "waiting", "unknown")] == [0] * 6
    recovered = "UPDATE hub.core_repo SET read_failure = NULL, read_failure_at = NULL, reconciled_at = %s WHERE id = %s"
    desk.execute(recovered, at(4), repo)
    link_pass(checkpoints)
    assert (state_of(checkpoints, link), agreed(checkpoints)) == (("open", None), [link])


@pytest.mark.parametrize("reader", READER_STATES)
def test_the_state_of_a_repositorys_reader_reaches_the_facts(checkpoints: Checkpoints, reader: str) -> None:
    """What the table of all combinations assumes of each state (`READERS`), and a name of the tied pull request."""
    task, _session = checkpoints.outbox.session()
    link, desk, wg = linked(checkpoints, task, 1), checkpoints.outbox.desk, UUID(checkpoints.scene.wg)
    tied(checkpoints, link)
    named_as_tied(checkpoints)
    desk.execute(f"UPDATE hub.core_repo SET {READER_STATES[reader]}")
    with checkpoints.outbox.hub.pool.connection() as connection:
        [[found]] = linkstates._facts(connection, wg, [(1, link)])
    assert (found.listed, found.readable, found.current) == READERS[reader]
    assert (found.tied, found.core, found.named, found.read, found.outdated) == (True, "open", True, "open", False)


@pytest.mark.parametrize("reader", ["current", "read_failure"])
def test_a_late_delivery_of_an_older_state_is_no_news_against_the_readers_row(
    checkpoints: Checkpoints, reader: str
) -> None:
    """GitHub delivers the close of a pull request that was opened again since: the reader's row holds the newer change
    and refuses it (`pulls.handoff.write_pull`), while the naming row, which has no state yet, takes it with the time of
    now. The next delivery, of a close after that change, is one while the reader fails."""
    task, _session = checkpoints.outbox.session()
    link, desk, now = linked(checkpoints, task, 1), checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    tied(checkpoints, link)
    named_as_tied(checkpoints)
    desk.execute("UPDATE hub.pr_link_pull SET state = NULL, read_at = NULL, github_at = NULL")
    desk.execute(f"UPDATE hub.core_repo SET {READER_STATES[reader]}")
    [(name, changed)] = desk.rows(
        "SELECT r.full_name, c.updated_at FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id"
    )
    late, new = changed - timedelta(minutes=1), changed + timedelta(minutes=1)
    for at, state in ((late, ("open", None)), (new, ("open", None) if reader == "current" else ("ended", "closed"))):
        payload = {"pull_request": {"number": 1, "state": "closed", "merged": False, "updated_at": at.isoformat()}}
        with checkpoints.outbox.hub.pool.connection() as connection:
            read_at = now + timedelta(minutes=5)
            assert from_delivery(connection, [checkpoints.scene.org], name, payload, read_at) == 1
        assert desk.rows("SELECT state, read_at FROM hub.pr_link_pull") == [("closed", read_at)]
        link_pass(checkpoints)
        assert state_of(checkpoints, link) == state


@pytest.mark.parametrize("reader", ["current", "read_failure"])
@pytest.mark.parametrize("first", ["settle", "link_states"])
def test_a_late_delivery_of_an_older_state_settles_no_closed_tasks_link(
    checkpoints: Checkpoints, reader: str, first: str
) -> None:
    """The same delivery for a link of a closed task that nobody watches, whose watch kept a conflict: neither job
    stores the older close, whichever runs first, also while the reader fails. A close after the change the reader's
    row holds is stored then."""
    task, _session = checkpoints.outbox.session()
    link, desk, hub = linked(checkpoints, task, 1), checkpoints.outbox.desk, checkpoints.outbox.hub
    tied(checkpoints, link)
    named_as_tied(checkpoints)
    watched(checkpoints, link, "conflict")
    close(checkpoints, task)
    desk.execute("UPDATE hub.pr_link_pull SET state = NULL, read_at = NULL, github_at = NULL")
    desk.execute(f"UPDATE hub.core_repo SET {READER_STATES[reader]}")
    [(name, changed)] = desk.rows(
        "SELECT r.full_name, c.updated_at FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id"
    )

    def both() -> int:
        """Both jobs once; the links `pulls.linked` settled."""
        if first == "link_states":
            link_pass(checkpoints)
        with hub.pool.connection() as connection, connection.transaction():
            settled = linked_pulls.settle(connection, hub.clock())
        if first == "settle":
            link_pass(checkpoints)
        return len(settled)

    def deliver(at: datetime) -> None:
        payload = {"pull_request": {"number": 1, "state": "closed", "merged": False, "updated_at": at.isoformat()}}
        with hub.pool.connection() as connection:
            assert from_delivery(connection, [checkpoints.scene.org], name, payload, hub.clock()) == 1

    deliver(changed - timedelta(minutes=1))
    for _look in range(2):
        assert both() == 0
        assert state_of(checkpoints, link) == ("open", None)
        assert desk.rows(KEPT, link) == [("conflict", True, True)]
    hub.clock.advance(60)
    deliver(changed + timedelta(minutes=1))
    both()
    ended = reader == "read_failure"
    assert state_of(checkpoints, link) == (("ended", "closed") if ended else ("open", None))
    assert desk.rows(KEPT, link) == [("closed", False, False) if ended else ("conflict", True, True)]


@pytest.mark.parametrize("change", ["number = number + 1", "repo = 'example-org/other'"])
def test_a_name_of_another_pull_request_than_the_tied_one_says_nothing(checkpoints: Checkpoints, change: str) -> None:
    """The link is tied to an open pull request by the hub's own record; the name in the clear is one of another pull
    request, which was closed or merged later."""
    task, _session = checkpoints.outbox.session()
    link, desk = linked(checkpoints, task, 1), checkpoints.outbox.desk
    tied(checkpoints, link)
    named_as_tied(checkpoints)
    desk.execute(f"UPDATE hub.core_repo SET {FAILS}")  # the own read counts against the reader's row only then
    later = checkpoints.outbox.hub.clock() + timedelta(minutes=1)
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed', read_at = %s", later)
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "closed")
    for state in ("closed", "merged"):
        desk.execute("UPDATE hub.pr_link_pull SET state = %s", state)
        if state == "closed":
            desk.execute(f"UPDATE hub.pr_link_pull SET {change}")
        link_pass(checkpoints)
        assert state_of(checkpoints, link) == ("open", None)


def beside(checkpoints: Checkpoints) -> tuple[str, str]:
    """Two links marked as one pull request: the first of a closed task, tied by the hub's record to an open pull
    request, with a kept conflict; the second of an open task, named as another one, which the reader of its repository
    holds as merged later."""
    outbox = checkpoints.outbox
    ended, _session = outbox.session()
    going, _session = outbox.session()
    first, second = linked(checkpoints, ended, 1), linked(checkpoints, going, 2)
    outbox.desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", first, second)
    tied(checkpoints, first)
    watched(checkpoints, first, "conflict")
    close(checkpoints, ended)
    now = outbox.hub.clock()
    other, name = str(uuid4()), "example-org/elsewhere"
    seed = Seed(outbox.hub.pool, str(outbox.scene.org), now)
    seed.repo(name, id=other, reader="ok", reconcile_seconds=60, read_at=now, reconciled_at=now)
    seed.pull(other, 2, id=str(uuid4()), state="merged", merged_at=now, closed_at=now)
    outbox.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
        " VALUES (%s, 1, %s, %s, %s, 2, 'member', %s, %s)",
        outbox.scene.wg,
        second,
        outbox.scene.org,
        name,
        outbox.scene.writer.id,
        now,
    )
    return first, second


KEPT = "SELECT state, conflict_key IS NOT NULL, conflict_since IS NOT NULL FROM hub.pr_link_watch WHERE tag = %s"


@pytest.fixture
def no_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job `pulls.linked` without an App of its own: it spreads the names and settles by the reader's rows."""
    monkeypatch.setattr(linked_pulls, "STATE", linked_pulls._State(made=True))


def older_pass(checkpoints: Checkpoints) -> int:
    """One pass of the older job `pulls.linked`; the number of links it settled."""
    hub = checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(dfx_app=None))
    return linked_pulls.run_pass(context)


def names(checkpoints: Checkpoints) -> dict[str, tuple[str, int]]:
    rows = checkpoints.outbox.desk.rows("SELECT tag, repo, number FROM hub.pr_link_pull")
    return {row[0]: (row[1], row[2]) for row in rows}


def rename(checkpoints: Checkpoints, link: str, repo: str, number: int) -> None:
    """A member's name of a link, by the route of `agent-platform pr name`."""
    items = [{"epoch": 1, "tag": link, "repo": repo, "number": number}]
    answer = checkpoints.scene.writer.browser.post(f"{path(checkpoints)}/pulls", json={"items": items})
    assert error(answer) == (200, {"named": 1, "unchanged": 0, "kept": 0, "no_link": 0})


@pytest.mark.usefixtures("no_app")
def test_a_member_link_named_as_another_pull_request_leaves_no_merge_on_the_tied_link(checkpoints: Checkpoints) -> None:
    """The case of the reviews of ff0cc3f4 and cdb3350a: the merge of the wrongly named pull request ended both links,
    and a job stored it on the watch row of the tied one, where it stayed final after the named link was removed - this
    job by the group, the older one by the name it gave the tied link."""
    first, second = beside(checkpoints)
    wg, now = UUID(checkpoints.scene.wg), checkpoints.outbox.hub.clock()
    for _pass in range(2):
        link_pass(checkpoints)
        assert older_pass(checkpoints) == 0
        assert names(checkpoints) == {second: ("example-org/elsewhere", 2)}
        link_pass(checkpoints)
        assert [state_of(checkpoints, link) for link in (first, second)] == [("open", None)] * 2
        assert agreed(checkpoints) == [second]
        assert checkpoints.outbox.desk.rows(KEPT, first) == [("conflict", True, True)]
    # the same under the locks of the settling, whatever a pass worked out before
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert linkstates.settle(connection, wg, {(1, first): "merged"}, now) == []
    assert error(checkpoints.scene.writer.browser.delete(f"{path(checkpoints)}/1/{second}")) == (200, {"deleted": True})
    link_pass(checkpoints)
    assert state_of(checkpoints, first) == ("open", None)
    assert agreed(checkpoints) == [first]
    assert checkpoints.outbox.desk.rows(KEPT, first) == [("conflict", True, True)]


@pytest.mark.usefixtures("no_app")
@pytest.mark.parametrize("by_watch", [False, True], ids=["by its involvement row", "by its watch row"])
def test_a_wrong_first_name_of_a_tied_link_settles_nothing(checkpoints: Checkpoints, by_watch: bool) -> None:
    """A member gives the tied link, which has no name of its own, the name of a merged pull request. Once the name says
    the pull request the link is tied to, its end settles as before."""
    first, second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    [(repo, name)] = desk.rows(
        "SELECT r.id, r.full_name FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id WHERE c.number = 1"
    )
    if by_watch:  # the record of the task without the link's involvement row, and the pull request its device reported
        desk.execute("DELETE FROM hub.pr_involvement")
        desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 1 WHERE tag = %s", repo, first)
    desk.execute("UPDATE hub.pr_link SET same_epoch = NULL, same_tag = NULL")
    rename(checkpoints, first, "example-org/elsewhere", 2)
    for _pass in range(2):
        assert older_pass(checkpoints) == 0
        link_pass(checkpoints)
        assert state_of(checkpoints, first) == ("open", None)
        assert desk.rows(KEPT, first) == [("conflict", True, True)]
    desk.execute("UPDATE hub.pr_link_pull SET repo = %s, number = 1 WHERE tag = %s", name, first)
    desk.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = updated_at WHERE number = 1")
    # tied and named as one, it takes its end beside a link named as another one too, which takes none
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", first, second)
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE state <> 'closed'")
    assert older_pass(checkpoints) == 1
    assert desk.rows(KEPT, first) == [("closed", False, False)]
    assert desk.rows(KEPT, second) == []


@pytest.mark.usefixtures("no_app")
@pytest.mark.parametrize("spread", [False, True], ids=["an unnamed link", "a link the job named"])
def test_a_corrected_name_takes_back_the_ends_the_old_one_put_on_the_other_links(
    checkpoints: Checkpoints, spread: bool
) -> None:
    """Two links marked as one, none tied: the only name, a merged pull request, ends both, and a job stores that on the
    unnamed one. A member then corrects the name to an open pull request: both are open, and no later pass stores the
    old end again."""
    first, second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    [(name,)] = desk.rows(
        "SELECT r.full_name FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id WHERE c.number = 1"
    )
    desk.execute("DELETE FROM hub.pr_involvement")  # no link is tied any more
    if spread:
        assert older_pass(checkpoints) == 1
        assert names(checkpoints) == dict.fromkeys((first, second), ("example-org/elsewhere", 2))
    link_pass(checkpoints)
    assert [state_of(checkpoints, link) for link in (first, second)] == [("ended", "merged")] * 2
    assert desk.rows(KEPT, first) == [("merged", False, False)]
    rename(checkpoints, second, name, 1)
    assert desk.rows(KEPT, first) == [("checking", False, False)]
    for _pass in range(2):
        assert [state_of(checkpoints, link) for link in (first, second)] == [("open", None)] * 2
        assert older_pass(checkpoints) == 0
        link_pass(checkpoints)
    assert desk.rows(KEPT, first) == [("checking", False, False)]


@pytest.mark.parametrize("report", [False, True], ids=["the holder writes nothing", "the holder reports the merge"])
def test_an_end_whose_row_is_held_during_the_correction_is_taken_back_by_a_later_pass(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], report: bool
) -> None:
    """The correction waits for no watch row, nor does the pass; the end stays only where the holder of the row stored
    it as its own word."""
    first, second = beside(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    [(name,)] = desk.rows(
        "SELECT r.full_name FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id WHERE c.number = 1"
    )
    desk.execute("DELETE FROM hub.pr_involvement")
    link_pass(checkpoints)
    assert desk.rows(KEPT, first) == [("merged", False, False)]
    hub.clock.advance(60)
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.pr_link_watch WHERE tag = %s FOR UPDATE", (first,))
        rename(checkpoints, second, name, 1)
        link_pass(checkpoints)
        assert desk.rows(KEPT, first) == [("merged", False, False)]
        if report:
            owner.execute("UPDATE hub.pr_link_watch SET checked_at = %s WHERE tag = %s", (hub.clock(), first))
    link_pass(checkpoints)
    assert linked_pulls.LEFT.take() == []
    assert desk.rows(KEPT, first) == [("merged" if report else "checking", False, False)]
    state = ("ended", "merged") if report else ("open", None)
    assert [state_of(checkpoints, link) for link in (first, second)] == [state] * 2


def test_a_database_error_while_an_end_is_taken_back_leaves_it_to_the_next_pass(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The pass took the ends a correction left and wrote the row when the database failed: the write is rolled back,
    the rest of the pass runs, and the end is not lost."""
    first, second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    [(name,)] = desk.rows(
        "SELECT r.full_name FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id WHERE c.number = 1"
    )
    desk.execute("DELETE FROM hub.pr_involvement")
    link_pass(checkpoints)
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.pr_link_watch WHERE tag = %s FOR UPDATE", (first,))
        rename(checkpoints, second, name, 1)
    take_back = linked_pulls.take_back
    written: list[str] = []

    def failing(connection: psycopg.Connection[Any], ends: Any) -> Any:
        taken, _left = take_back(connection, ends)
        written.extend(end.tag for end in taken)
        connection.execute("SELECT 1 / 0")

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR, logger="agent_hub.contexts"):
        patched.setattr(linked_pulls, "take_back", failing)
        link_pass(checkpoints)
    assert written == [first]
    assert [record.levelno for record in caplog.records if "a rename left" in record.message] == [logging.ERROR]
    assert desk.rows(KEPT, first) == [("merged", False, False)]
    link_pass(checkpoints)
    assert linked_pulls.LEFT.take() == []
    assert desk.rows(KEPT, first) == [("checking", False, False)]
    assert [state_of(checkpoints, link) for link in (first, second)] == [("open", None)] * 2


@pytest.mark.usefixtures("no_app")
def test_a_corrected_name_keeps_the_tie_of_the_links_watch(checkpoints: Checkpoints) -> None:
    """The link is tied by the pull request its device's watch named and the task's record. A member names it wrongly,
    then wrongly again: it stays tied, and neither name ends it. A pull request the record does not tie goes."""
    first, _second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = 1")
    desk.execute("DELETE FROM hub.pr_involvement")
    desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 1 WHERE tag = %s", repo, first)
    desk.execute("UPDATE hub.pr_link SET same_epoch = NULL, same_tag = NULL")
    rename(checkpoints, first, "example-org/third", 3)
    rename(checkpoints, first, "example-org/elsewhere", 2)
    named = "SELECT repo_id, number FROM hub.pr_link_watch WHERE tag = %s"
    assert desk.rows(named, first) == [(repo, 1)]
    for _pass in range(2):
        assert older_pass(checkpoints) == 0
        link_pass(checkpoints)
        assert state_of(checkpoints, first) == ("open", None)
    desk.execute("UPDATE hub.pr_link_watch SET number = 9 WHERE tag = %s", first)
    rename(checkpoints, first, "example-org/third", 3)
    assert desk.rows(named, first) == [(None, None)]


@pytest.mark.parametrize("change", ["nothing", "a tie", "the root is left", "the link leaves", "the name is gone"])
def test_a_name_is_spread_only_while_its_group_is_as_it_was_read(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """`linked.spread` reads its candidates without a lock; another connection commits a change before the insert."""
    first, second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute("DELETE FROM hub.pr_involvement")
    if change == "the link leaves":  # the named link is the root, so the group keeps its root and its name
        desk.execute("UPDATE hub.pr_link SET same_epoch = NULL, same_tag = NULL")
        desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", second, first)
    lock = linked_pulls.lock_names

    def changed(connection: psycopg.Connection[Any]) -> None:
        if change == "a tie":
            tied(checkpoints, first)
        elif change in ("the root is left", "the link leaves"):
            desk.execute("UPDATE hub.pr_link SET same_epoch = NULL, same_tag = NULL")
        elif change == "the name is gone":
            desk.execute("DELETE FROM hub.pr_link WHERE tag = %s", second)
        lock(connection)

    monkeypatch.setattr(linked_pulls, "lock_names", changed)
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert linked_pulls.spread(connection, checkpoints.outbox.hub.clock()) == (1 if change == "nothing" else 0)
    assert (first in names(checkpoints)) == (change == "nothing")


def test_the_readers_end_is_stored_only_where_all_ties_say_its_pull_request(checkpoints: Checkpoints) -> None:
    """`watch.reader_ended` for a link whose watch row names a merged pull request tied to its task: marked as one with
    a link tied to another pull request it takes no end, alone it does. A kept close is open again by its own tie."""
    first, second = beside(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE state <> 'closed'")
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = 2")
    desk.execute("UPDATE hub.core_repo SET coordinated = true")
    watched(checkpoints, second, "clean")
    desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 2 WHERE tag = %s", repo, second)
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 2, task_id, gen_random_uuid(), 'created', 'operation', now()"
        " FROM hub.pr_link WHERE tag = %s",
        checkpoints.scene.org,
        repo,
        second,
    )

    def ended() -> list[str]:
        with hub.pool.connection() as connection, connection.transaction():
            return [link for _org, _wg, _epoch, link in watch.reader_ended(connection, now=hub.clock())]

    assert ended() == []
    [(merged_at, closed_at)] = desk.rows("SELECT merged_at, closed_at FROM hub.core_pull WHERE number = 2")
    desk.execute("UPDATE hub.core_pull SET state = 'open', merged_at = NULL, closed_at = NULL WHERE number = 2")
    desk.execute("UPDATE hub.pr_link_watch SET state = 'closed' WHERE tag = %s", second)
    assert ended() == [second]
    assert desk.rows(KEPT, second) == [("checking", False, False)]
    desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = %s, closed_at = %s WHERE number = 2",
        merged_at,
        closed_at,
    )
    assert ended() == []
    desk.execute("UPDATE hub.pr_link SET same_epoch = NULL, same_tag = NULL")
    assert ended() == [second]
    assert desk.rows(KEPT, first) == [("conflict", True, True)]


@pytest.mark.usefixtures("no_app")
@pytest.mark.parametrize("own", ["tie", "name", "report"])
def test_a_corrected_name_leaves_an_end_that_is_not_the_old_names(checkpoints: Checkpoints, own: str) -> None:
    """The other link keeps an end of its own: it is tied to its pull request, it is named as a third one, or its watch
    says another end than the hub holds of the old name's pull request."""
    first, second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    kept = "closed" if own == "report" else "merged"
    desk.execute(
        "UPDATE hub.pr_link_watch SET state = %s, conflict_key = NULL, conflict_since = NULL, conflict_at = NULL", kept
    )
    if own != "tie":
        desk.execute("DELETE FROM hub.pr_involvement")
    if own == "name":
        rename(checkpoints, first, "example-org/third", 3)
    rename(checkpoints, second, "example-org/fourth", 4)
    assert desk.rows(KEPT, first) == [(kept, False, False)]


@pytest.mark.usefixtures("no_app")
def test_an_end_is_stored_only_on_the_links_of_the_pull_request_that_ended(checkpoints: Checkpoints) -> None:
    """Links that say more than one pull request: the tied one takes the end the hub holds of its own, the one named as
    another none, and where two ties contradict each other none does, by either job."""
    first, second = beside(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE state <> 'closed'")
    desk.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = updated_at WHERE number = 1")
    assert older_pass(checkpoints) == 0
    link_pass(checkpoints)
    assert [state_of(checkpoints, link) for link in (first, second)] == [("ended", "closed")] * 2
    assert desk.rows(KEPT, first) == [("closed", False, False)]
    assert desk.rows(KEPT, second) == []
    # tied to the merged one now: which of the two the group is, is not known
    desk.execute("DELETE FROM hub.pr_link_watch")
    watched(checkpoints, first, "conflict")
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = 2")
    watched(checkpoints, second, "clean")
    desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 2 WHERE tag = %s", repo, second)
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 2, task_id, gen_random_uuid(), 'created', 'operation', now()"
        " FROM hub.pr_link WHERE tag = %s",
        checkpoints.scene.org,
        repo,
        second,
    )
    linkstates.ASKED.add(UUID(checkpoints.scene.wg), [(1, first)])
    assert older_pass(checkpoints) == 0
    link_pass(checkpoints)
    assert [state_of(checkpoints, link) for link in (first, second)] == [("ended", "closed")] * 2
    assert [desk.rows(KEPT, link)[0][0] for link in (first, second)] == ["conflict", "clean"]


def test_the_commits_of_the_jobs_wait_for_the_disk_only_where_they_settle(
    checkpoints: Checkpoints, migrated_db: HubDatabase
) -> None:
    """The states, the figures and the totals are derived, so neither the fill nor a pass that changes rows, nor one
    that changes none, waits for the disk; the end stored on a watch row is not, so its commit waits."""
    task, _session = checkpoints.outbox.session()
    links = [linked(checkpoints, task, number) for number in (1, 2)]
    held_open(checkpoints)
    desk, wg, now = checkpoints.outbox.desk, UUID(checkpoints.scene.wg), checkpoints.outbox.hub.clock()
    with watched_pool(migrated_db) as (pool, commits):
        context = SimpleNamespace(**{**vars(job_context(checkpoints)), "pool": pool})
        with timing.attributed("the fill of the states"):
            assert linkstates.fill(context) == len(links)
        assert commits.none_waited("the fill of the states") > 0
        desk.execute("UPDATE hub.pr_link_pull SET read_error = 'failed' WHERE tag = %s", links[0])
        with timing.attributed("a pass over the states"):
            assert LinkStates()(context) == 1
            assert LinkStates()(context) == 0
        assert commits.none_waited("a pass over the states") > 0
        desk.execute("UPDATE hub.pr_link_pull SET state = 'merged', read_error = NULL WHERE tag = %s", links[0])
        close(checkpoints, task)
        with timing.attributed("settling"), pool.connection() as connection:
            assert linkstates.settle(connection, wg, {(1, links[0]): "merged"}, now) == [(1, links[0])]
    assert ("job settling", True) in commits.seen


@pytest.mark.parametrize(
    ("closed", "read", "kept", "opened"),
    [(1, 2, 3, False), (1, 3, 3, False), (3, 3, 1, False), (3, 2, 1, False), (1, 3, 2, True), (2, 3, 1, True)],
)
def test_a_closed_link_is_open_again_only_by_a_read_after_its_newest_close(
    checkpoints: Checkpoints, closed: int, read: int, kept: int, opened: bool
) -> None:
    """The minutes of a device's outcome, of the hub's read as open and of the close the watch kept: the watch goes on
    checking some closed links, so its close can be newer than the outcome."""
    task, session = checkpoints.outbox.session()
    link, desk = linked(checkpoints, task, 1, session=session, outcome="closed"), checkpoints.outbox.desk
    watched(checkpoints, link, "closed")
    held_open(checkpoints)
    start = checkpoints.outbox.hub.clock() - timedelta(minutes=10)
    times = (
        ("pr_link", "outcome_seen_at", closed),
        ("pr_link_pull", "state = 'open', read_at", read),
        ("pr_link_watch", "checked_at", kept),
    )
    for table, column, minute in times:
        desk.execute(f"UPDATE hub.{table} SET {column} = %s", start + timedelta(minutes=minute))
    for _pass in range(2):
        link_pass(checkpoints)
        assert state_of(checkpoints, link) == (("open", None) if opened else ("ended", "closed"))
        assert agreed(checkpoints) == ([link] if opened else [])
        assert tags(page(checkpoints, state="open", task=task)) == ([link] if opened else [])


@pytest.mark.parametrize(
    "change",
    ["unlisted_at = now()", "read_error = 'forbidden'", "reader = 'not_configured', reconcile_seconds = NULL"],
)
def test_an_open_row_the_reader_does_not_keep_now_opens_no_link_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Such a row says nothing (`Fact.held`), so its closed link takes no place among those looked at in every pass."""
    task, _session = checkpoints.outbox.session()
    link, desk, wg = linked(checkpoints, task, 1), checkpoints.outbox.desk, UUID(checkpoints.scene.wg)
    tied(checkpoints, link, state="closed", closed_at=checkpoints.outbox.hub.clock())
    link_pass(checkpoints)
    desk.execute("UPDATE hub.core_pull SET state = 'open', closed_at = NULL")
    monkeypatch.setattr(linkstates, "_NEXT", f"SELECT * FROM ({linkstates._NEXT}) walk WHERE false")

    def opened() -> dict[UUID, list[tuple[int, str]]]:
        with checkpoints.outbox.hub.pool.connection() as connection:
            return LinkStates()._ended(connection)

    assert opened() == {wg: [(1, link)]}
    desk.execute(f"UPDATE hub.core_repo SET {change}")
    assert opened() == {}


def test_an_own_read_that_says_nothing_of_a_closed_link_does_not_look_for_it_as_opened_again(
    checkpoints: Checkpoints,
) -> None:
    """The own read as open of a tied and closed link finds it only while it is of the same pull request
    (`_facts_sql`) and the reader does not hold that one current: only then can it open the link."""
    task, _session = checkpoints.outbox.session()
    link, desk, wg = linked(checkpoints, task, 1), checkpoints.outbox.desk, UUID(checkpoints.scene.wg)
    tied(checkpoints, link, state="closed", closed_at=checkpoints.outbox.hub.clock())
    named_as_tied(checkpoints)
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "closed")

    def opened() -> list[tuple[Any, ...]]:
        with checkpoints.outbox.hub.pool.connection() as connection:
            rows: list[tuple[Any, ...]] = connection.execute(linkstates._REOPENED, {"most": 10}).fetchall()
        return rows

    assert opened() == []
    desk.execute(f"UPDATE hub.core_repo SET {FAILS}")
    assert opened() == [(wg, 1, link)]
    desk.execute("UPDATE hub.pr_link_pull SET number = number + 1")
    assert opened() == []


@pytest.mark.parametrize(("core", "own"), [("open", "open"), ("open", "closed"), ("closed", "open")])
@pytest.mark.parametrize("before", ["no core repository", "listed under another ID"])
def test_a_closed_link_is_opened_again_in_the_next_pass_once_the_reader_keeps_its_repository(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, before: str, core: str, own: str
) -> None:
    """The state was stored without an ID of the reader's repository, or with the one of a row that is unlisted now, and
    neither the walk nor a request reaches the link: the row the reader holds current as open is found by the link's
    name, whatever the own read says, one it holds as closed keeps the link closed, and another pull request's name
    finds nothing."""
    task, _session = checkpoints.outbox.session()
    link, hub, desk = linked(checkpoints, task, 1), checkpoints.outbox.hub, checkpoints.outbox.desk
    held_open(checkpoints)
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed'")
    [(name, number)] = desk.rows("SELECT repo, number FROM hub.pr_link_pull WHERE tag = %s", link)

    def listed(state: str) -> UUID:
        now, repo = hub.clock(), uuid4()
        seed = Seed(hub.pool, str(checkpoints.scene.org), now)
        seed.repo(name, id=str(repo), reader="ok", reconcile_seconds=60, read_at=now, reconciled_at=now)
        seed.pull(str(repo), number, id=str(uuid4()), state=state, closed_at=None if state == "open" else now)
        return repo

    def opened() -> dict[UUID, list[tuple[int, str]]]:
        with hub.pool.connection() as connection:
            return LinkStates()._ended(connection)

    old = None if before == "no core repository" else listed("closed")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "closed")
    assert desk.rows("SELECT repo_id FROM hub.pr_link_state WHERE tag = %s", link) == [(old,)]
    monkeypatch.setattr(linkstates, "_NEXT", f"SELECT * FROM ({linkstates._NEXT}) walk WHERE false")
    assert opened() == {}
    desk.execute("UPDATE hub.core_repo SET unlisted_at = %s", hub.clock())
    listed(core)
    desk.execute("UPDATE hub.pr_link_pull SET state = %s, read_at = %s", own, hub.clock())
    assert opened() == ({UUID(checkpoints.scene.wg): [(1, link)]} if core == "open" else {})
    if old is not None:
        desk.execute("UPDATE hub.pr_link_pull SET number = number + 1")
        assert opened() == {}
        desk.execute("UPDATE hub.pr_link_pull SET number = number - 1")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == (("open", None) if core == "open" else ("ended", "closed"))


def test_a_closed_link_beside_one_that_goes_on_is_not_looked_for_as_opened_again(checkpoints: Checkpoints) -> None:
    """The pass works it out with the link that goes on; it takes no place among those looked at in every pass. Once the
    other link is closed as well it is one of them, until the hub reads the pull request again."""
    task, session = checkpoints.outbox.session()
    first, second = (linked(checkpoints, task, number, session=session) for number in (1, 2))
    desk, wg, now = checkpoints.outbox.desk, UUID(checkpoints.scene.wg), checkpoints.outbox.hub.clock()
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", first, second)
    closing = "UPDATE hub.pr_link SET outcome = 'closed', outcome_at = %s, outcome_seen_at = %s WHERE tag = %s"
    desk.execute(closing, now, now, first)
    stored_states(checkpoints, one=True)

    def opened() -> dict[UUID, list[tuple[int, str]]]:
        with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
            rows = connection.execute(linkstates._REOPENED, {"most": 10}).fetchall()
        return linkstates._by_workgroup(sorted(rows))

    assert [state_of(checkpoints, link) for link in (first, second)] == [("ended", "closed"), ("open", None)]
    assert opened() == {}
    desk.execute(closing, now, now, second)
    link_pass(checkpoints)
    assert agreed(checkpoints) == []
    assert opened() == {wg: sorted([(1, first), (1, second)])}
    desk.execute("UPDATE hub.pr_link_pull SET read_at = %s", now + timedelta(minutes=1))
    link_pass(checkpoints)
    assert {state_of(checkpoints, link) for link in (first, second)} == {("open", None)}
    assert len(agreed(checkpoints)) == 1


def test_a_link_renamed_between_the_look_and_the_settling_keeps_no_end_of_the_old_pull_request(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """A pass worked out that a closed task's link is merged; before it stores that, a member names another pull request
    for the link, which is open. Nothing is settled: `merged` would be final on the watch row and stop every further
    read. The same end is stored where nothing changed, and left to the next pass while someone else holds a row."""
    task, _session = checkpoints.outbox.session()
    link, hub, desk = linked(checkpoints, task, 1), checkpoints.outbox.hub, checkpoints.outbox.desk
    held_open(checkpoints)
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged'")
    close(checkpoints, task)
    wg, key, now = UUID(checkpoints.scene.wg), (1, link), hub.clock()
    rows = "SELECT state FROM hub.pr_link_watch WHERE tag = %s"
    with hub.pool.connection() as connection:
        _changed, ends = linkstates.refresh(connection, wg, [key], now, 90)
        assert ends == {key: "merged"}
        # the member's change, as `pulls.linked` stores it: another number, read as open
        desk.execute("UPDATE hub.pr_link_pull SET number = number + 1, state = 'open'")
        assert linkstates.settle(connection, wg, ends, now) == []
        assert desk.rows(rows, link) == []
        linkstates.refresh(connection, wg, [key], now, 90)
        assert state_of(checkpoints, link) == ("open", None)
        # back to the merged one: held by another transaction it is left, free it is settled
        desk.execute("UPDATE hub.pr_link_pull SET number = number - 1, state = 'merged'")
        for table in ("pr_link", "pr_link_pull"):
            with owner.transaction():
                owner.execute(f"SELECT 1 FROM hub.{table} WHERE tag = %s FOR UPDATE", (link,))
                assert linkstates.settle(connection, wg, ends, now) == []
        assert linkstates.settle(connection, wg, ends, now) == [key]
    assert desk.rows(rows, link) == [("merged",)]


def agreed(checkpoints: Checkpoints) -> list[str]:
    """The tags of the open list, once its rows and its figures agree: in all and for each person."""
    listing = page(checkpoints, state="open", total="true", people="50")
    persons = Counter(row["person_id"] for row in listing["items"])
    assert listing["total"] == listing["counts"]["open"] == len(listing["items"])
    assert {row["person_id"]: row["count"] for row in listing["open_people"]} == persons
    assert listing["open_people_total"] == len(persons)
    for person, number in persons.items():
        own = page(checkpoints, state="open", total="true", person=person)
        assert own["total"] == own["counts"]["open"] == len(own["items"]) == number
    return sorted(tags(listing))


def test_the_list_and_its_figures_agree_after_every_change_before_the_next_pass(checkpoints: Checkpoints) -> None:
    """A request right after a removed link answers no row and the figure 0, and one right after a changed person the
    row, the filter and the figures of the new one: the change stores them in its own transaction. A link nobody worked
    out and a changed state move the rows and the figures together with the pass, and until then neither."""
    task, _session = checkpoints.outbox.session()
    first, desk = linked(checkpoints, task, 1), checkpoints.outbox.desk
    stored_states(checkpoints)
    assert agreed(checkpoints) == [first]
    writer = checkpoints.scene.writer.browser
    assert error(writer.delete(f"{path(checkpoints)}/1/{first}")) == (200, {"deleted": True})
    assert agreed(checkpoints) == []
    listing = page(checkpoints, state="open", total="true")
    assert (listing["items"], listing["total"], listing["counts"]["open"], listing["stale_people"]) == ([], 0, 0, [])

    second, third = sorted((linked(checkpoints, task, 2), linked(checkpoints, task, 3)))
    assert agreed(checkpoints) == []
    stored_states(checkpoints)
    assert agreed(checkpoints) == [second, third]
    before = page(checkpoints, state="open")["items"][0]["person_id"]
    other = next(who.id for who in (checkpoints.scene.reader, checkpoints.scene.writer) if who.id != before)
    assert put_person(checkpoints, second, other)[0] == 200
    for _look in range(2):  # at once, and the same after a pass
        assert agreed(checkpoints) == [second, third]
        found = page(checkpoints, state="open", person=other, total="true")
        assert (tags(found), found["total"], found["counts"]["open"]) == ([second], 1, 1)
        assert tags(page(checkpoints, state="open", person=before)) == [third]
        link_pass(checkpoints)
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed' WHERE tag = %s", second)
    assert agreed(checkpoints) == [second, third]
    link_pass(checkpoints)
    assert agreed(checkpoints) == [third]


def test_a_request_answers_the_stored_rows_and_figures_as_they_stand(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101: every state, age class, `stale`, figure, person, total and shown fact is the stored value, changed
    here behind the job's back to one no link gives - and no answer follows from the links or the clock."""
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
        for stale in (False, True):  # stored for itself: neither the age class nor the state decides it
            changed = "UPDATE hub.pr_link_state SET age_hours = %s, opened_at = %s, stale = %s"
            desk.execute(changed, hours, opened, stale)
            row = page(checkpoints, state="open", age=name)["items"][0]
            assert (row["age"], row["stale"], row["opened_at"]) == (name, stale, format_time(opened))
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
            assert "total" not in page(checkpoints, state="open", kept="clean", auto="waiting", **query)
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
            assert {"person_id": person, "count": of("open", max(hours, 24), person)} in short["stale_people"]
            assert short["open_people_total"] == of("people")
            assert short["stale_people_total"] == of("people", max(hours, 24))
    # the state itself and what a row shows besides, in the list and in the read of the one link
    at = format_time(opened)
    seen = {
        "watch": {"state": "conflict", "checked_at": at, "conflict_since": at, "told_at": None, "current": False},
        "untold": {"since": at, "basis": "conflict", "reason": "keeper"},
        "auto_merge": {**NO_AUTO_MERGE, "setting": "on", "state": "stopped", "reason": "checks", "refusals": 3},
        "obligation": {"state": "review", "opened_at": at, "fix": None},
    }
    for stale in (True, False):
        desk.execute(
            "UPDATE hub.pr_link_state SET state = 'unknown', reason = 'read_failed', age_hours = 72, stale = %s,"
            " shown = %s",
            stale,
            Jsonb(seen),
        )
        assert page(checkpoints, state="open")["items"] == []
        status, one = error(scene.reader.browser.get(f"{path(checkpoints)}/1/{link}"))
        assert status == 200
        for row in (page(checkpoints, state="unknown")["items"][0], one):
            assert (row["state"], row["state_reason"]) == ("unknown", "read_failed")
            assert (row["age"], row["stale"]) == ("3d", stale)
            assert {name: row[name] for name in seen} == seen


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
    # on again, but its repository is no longer listed: the hub's own read still says open, and the hub merges nothing
    # there although the repository's row keeps `coordinated`
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_release SET enabled = true")
    named_as_tied(checkpoints)
    link_pass(checkpoints)
    assert page(checkpoints, state="open")["counts"]["waiting"] == 1
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now()")
    link_pass(checkpoints)
    found = page(checkpoints, state="open")
    assert (found["counts"]["open"], found["counts"]["waiting"]) == (5, 0)


def test_a_reopened_pull_request_keeps_no_auto_merge_of_its_ended_link(checkpoints: Checkpoints) -> None:
    """A link a device reported closed whose pull request is open again: the hub merges nothing for a link with an
    outcome, so neither a stored `waiting` nor a stored `stopped` is counted, shown or moves its place."""
    task, session = checkpoints.outbox.session()
    links = [linked(checkpoints, task, number, session=session, outcome="closed") for number in (1, 2)]
    earlier = "UPDATE hub.pr_link SET outcome_seen_at = outcome_seen_at - interval '1 minute'"
    checkpoints.outbox.desk.execute(earlier)  # the hub reads the pull requests as open after that
    merge_account(checkpoints)
    for link, state in zip(links, ("waiting", "stopped"), strict=True):
        tied(checkpoints, link)
        auto_state(checkpoints, link, state, "checks")
    link_pass(checkpoints)
    listing = page(checkpoints, state="open")
    assert sorted(tags(listing)) == sorted(links)
    assert listing["counts"]["waiting"] == 0
    assert {row["auto_merge"]["state"] for row in listing["items"]} == {None}
    for auto in ("waiting", "stopped"):
        none = page(checkpoints, state="open", auto=auto, total="true")
        assert (none["items"], none["total"]) == ([], 0)
    assert checkpoints.outbox.desk.rows("SELECT DISTINCT auto, rank FROM hub.pr_link_state") == [(None, 3)]


# --- the first fill --------------------------------------------------------------------------------------------------


@pytest.fixture
def old_links(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> list[str]:
    """Two links of before the migration: no row, and one the trigger made that nobody worked out."""
    task, _session = checkpoints.outbox.session()
    found = [linked(checkpoints, task, number) for number in (1, 2)]
    for link in found:
        tied(checkpoints, link)
    owner.execute("DELETE FROM hub.pr_link_state WHERE tag = %s", (found[0],))
    return found


class Slept:
    """The clock of the fill whose `sleep` runs `then` instead of waiting."""

    def __init__(self, then: Callable[[], object] = lambda: None) -> None:
        self.monotonic, self.then, self.slept = time.monotonic, then, list[float]()

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.then()


def test_the_fill_makes_and_works_out_every_row_once(checkpoints: Checkpoints, old_links: list[str]) -> None:
    assert linkstates.fill(job_context(checkpoints)) == 2
    assert {state_of(checkpoints, link) for link in old_links} == {("open", None)}
    listing = page(checkpoints, state="open")
    assert (sorted(tags(listing)), listing["counts"]["open"]) == (sorted(old_links), 2)
    assert linkstates.fill(job_context(checkpoints)) == 0


def test_a_second_starter_waits_for_the_first_and_fills_what_it_left(
    checkpoints: Checkpoints, old_links: list[str], owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock another process holds is waited for, never skipped: with it the links are filled, and where it is not
    given back in time the job fails, so the hub does not start with links nobody looked at. A hub without such a link
    asks for no lock."""
    owner.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
    monkeypatch.setattr(linkstates, "LOCK_WAIT", 0.0)
    with pytest.raises(RuntimeError, match="another process held the lock"):
        linkstates.fill(job_context(checkpoints))
    monkeypatch.setattr(linkstates, "LOCK_WAIT", 60.0)
    clock = Slept(lambda: owner.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,)))
    monkeypatch.setattr(linkstates, "time", clock)
    assert linkstates.fill(job_context(checkpoints)) == len(old_links)
    assert clock.slept == [linkstates.LOCK_POLL]
    owner.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
    assert linkstates.fill(job_context(checkpoints)) == 0
    owner.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))


def test_a_workgroup_that_fails_is_filled_again_and_fails_the_start_when_it_stays_unfilled(
    checkpoints: Checkpoints,
    old_links: list[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, real, calls = Slept(), linkstates.refresh, list[int]()
    monkeypatch.setattr(linkstates, "time", clock)

    def refresh(connection: Any, *values: Any, **named: Any) -> Any:
        calls.append(1)
        if len(calls) <= linkstates.FILL_ROUNDS + 1:
            connection.execute("SELECT 1 / 0")
        return real(connection, *values, **named)

    monkeypatch.setattr(linkstates, "refresh", refresh)
    with caplog.at_level(logging.ERROR, logger="agent_hub.contexts"):
        with pytest.raises(RuntimeError, match="2 links stayed without a state"):
            linkstates.fill(job_context(checkpoints))
        assert (len(calls), len(clock.slept)) == (linkstates.FILL_ROUNDS, linkstates.FILL_ROUNDS - 1)
        # the next start fails once more in its first round and fills them in the second
        assert linkstates.fill(job_context(checkpoints)) == len(old_links)
    failed = f"{linkstates.FILL_JOB} workgroup {checkpoints.scene.wg} failed"
    assert [record.getMessage() for record in caplog.records] == [failed] * (linkstates.FILL_ROUNDS + 1)
    assert {state_of(checkpoints, link) for link in old_links} == {("open", None)}


def test_the_fill_looks_for_its_links_in_pages(
    checkpoints: Checkpoints, old_links: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linkstates, "PAGE", 1)
    assert linkstates.fill(job_context(checkpoints)) == len(old_links)


def test_the_hub_serves_only_after_the_fill() -> None:
    [job] = [job for job in jobs.JOBS if job.name == linkstates.FILL_JOB]
    assert (job.at_start, job.run) == (True, linkstates.fill)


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

    def refresh(connection: Any, *_: Any, **_named: Any) -> Any:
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
    """A pass looks at the live links and `WALK` others from where the last one stopped, so what changed of an ended
    link is stored after some passes, and the walk begins anew at its end; batches hold whole pull requests."""
    task, _session = checkpoints.outbox.session()
    for number in range(1, 4):
        linked(checkpoints, task, number)
    stored_states(checkpoints)
    desk = checkpoints.outbox.desk
    links = [row[0] for row in desk.rows("SELECT tag FROM hub.pr_link_state ORDER BY wg_id, epoch, tag")]
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed'")
    link_pass(checkpoints)
    assert {state_of(checkpoints, link) for link in links} == {("ended", "closed")}
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged'")
    monkeypatch.setattr(linkstates, "WALK", 1)
    monkeypatch.setattr(linkstates, "WALK_SECONDS", 0.0)
    job, context = LinkStates(), job_context(checkpoints)
    for walked in range(1, 4):
        assert job(context) == 1
        found = [state_of(checkpoints, link)[1] for link in links]
        assert found == ["merged"] * walked + ["closed"] * (3 - walked)
    assert job(context) == 0  # behind the last link
    assert job._after is None
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = ANY(%s)", links[0], links[1:])
    wg = UUID(checkpoints.scene.wg)
    with checkpoints.outbox.hub.pool.connection() as connection:
        single = linked(checkpoints, task, 9)
        batches = list(linkstates._batches(connection, wg, [(1, links[0]), (1, single)], 2))
    pulls = [[sorted(pull) for pull in batch] for batch in batches]
    assert sorted(pulls) == sorted([[[(1, link) for link in links]], [[(1, single)]]])


def test_a_wake_soon_after_the_walk_leaves_the_ended_links_out(checkpoints: Checkpoints) -> None:
    """The walk goes on at most every `WALK_SECONDS`; a pass before that looks at no ended link nothing asked for."""
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    stored_states(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link_pull SET state = 'closed'")
    job, context = LinkStates(), job_context(checkpoints)
    now = context.clock()
    context.clock = lambda: now
    assert job(context) == 1
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged'")
    now += timedelta(seconds=linkstates.WALK_SECONDS - 1)
    assert (job(context), state_of(checkpoints, link)) == (0, ("ended", "closed"))
    now += timedelta(seconds=1)
    assert (job(context), state_of(checkpoints, link)) == (1, ("ended", "merged"))


def test_a_members_change_wakes_the_job(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    task, _session = checkpoints.outbox.session()
    link, writer = linked(checkpoints, task, 1), checkpoints.scene.writer
    assert put_person(checkpoints, link, writer.id)[0] == 200
    assert woken == [linkstates.JOB]
    # a row shows its auto-merge, so its setting is such a change too
    set_on = writer.browser.put(f"{path(checkpoints)}/1/{link}/auto-merge", json={"setting": "on"})
    assert set_on.status_code == 200
    assert woken == [linkstates.JOB] * 2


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
