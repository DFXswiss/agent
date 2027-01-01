"""U-HUB-automerge (ADR-695, addendum of 2026-12-31): the hub names why a link waits by itself - in its own pass and
right after a build that changed the facts (`hubdecide.name_waits`, `store.name_wait`) -, and changes nothing else.

Red on the old state: the hub's pass rolled a decision that is only a wait back with its reason, so the shown reason
changed only with a device's report, and a finished draft showed `draft`, whatever kept the hub from marking it ready
(eight pull requests on 2026-12-31)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import check_details, hubdecide, hubfacts, ignores, selfmerge, store
from agent_hub.automerge.rules import checks
from agent_hub.contexts import linkstates
from agent_hub.mergepolicy import kept as wg_kept
from agent_hub.merging import policy
from agent_hub.operations import readying
from agent_hub.stream import publish
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import (
    FACTS,
    HEAD,
    NEW_HEAD,
    OTHER_FACTS,
    READ,
    THIRD_FACTS,
    events,
    facts,
    full,
    merge_item,
    ready,
    setting,
    shown,
)
from tests.platform.hub.automerge.test_executor_handover import core_repo, counted_decisions, kept
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_hubdecide_again import end, handed, untold
from tests.platform.hub.automerge.test_hubfacts_lifecycle import Scene
from tests.platform.hub.automerge.test_hubfacts_told import changed, draft_built
from tests.platform.hub.automerge.test_mergerules import frames
from tests.platform.hub.automerge.test_opt_out_per_pull import other_link
from tests.platform.hub.automerge.test_selfmerge import UNCLASSED, pull_of, switched, unreviewed
from tests.platform.hub.contexts.support import Checkpoints, link_pass
from tests.platform.hub.contexts.test_pr_links import TAG

ROWS_OPEN: dict[str, Any] = {checks.ROWS: checks.OPEN}
"""The rows of the heavy runs are open."""


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    before = selfmerge._BOUND[0]
    hubdecide.WAITING.clear()
    hubdecide._UNNAMED.clear()
    linkstates.TELL.take()
    yield
    selfmerge._BOUND[0] = before
    hubdecide.WAITING.clear()
    hubdecide._UNNAMED.clear()
    linkstates.TELL.take()
    policy.set_hand_over(False)
    policy.configure()


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The wakes of the job that stores what the lists show of the links."""
    found: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", found.append)
    return found


def draft(checkpoints: Checkpoints, **changes: Any) -> None:
    """The hub's facts of the link's head: a draft with both reviews clean and these changes."""
    finished(checkpoints, facts(draft=True, **{**READ, **changes}))


def name(checkpoints: Checkpoints, **options: Any) -> int:
    """Name the links of the pull request as a build does; the clock moves, so a write would show."""
    hub = checkpoints.outbox.desk.hub
    hub.clock.advance(1)
    return hubdecide.name_waits(hub.pool, hub.clock, [pull_of(checkpoints)], **options)


def noted(checkpoints: Checkpoints) -> Any:
    [(found,)] = checkpoints.outbox.desk.rows("SELECT noted FROM hub.auto_merge_state WHERE tag = %s", TAG)
    return found


HELD: list[tuple[str, dict[str, Any]]] = [
    ("draft_hold", {"draft_hold": "held"}),
    ("review1", {"review1": "defects"}),
    ("review2", {"review2": "defects"}),
    ("review2", {"review2": "missing"}),
    ("checks", {"checks": "failure", "red_checks": True}),
    ("heavy_rows", ROWS_OPEN),
    ("heavy_rows", {checks.ROWS: "failure"}),
    ("changes_requested", {"changes_requested": True}),
    ("pr_text", {"wording": False}),
    ("summary_missing", {hubfacts.SUMMARY_BOTH: False}),
    ("heavy_rows", {**ROWS_OPEN, "changes_requested": True, hubfacts.SUMMARY_BOTH: False}),
]


@pytest.mark.parametrize("way", ["pass", "build"])
@pytest.mark.parametrize(("reason", "changes"), HELD)
def test_a_held_draft_names_its_hold_without_a_device_and_once(
    checkpoints: Checkpoints, reason: str, changes: dict[str, Any], way: str
) -> None:
    """The reason is stored and shown at once with one audit row of the hub; no Ready, no start of the checks, no mark
    that the task was told and no order; again, with nothing new, nothing is written."""
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **changes)

    def look() -> int:
        hubdecide.WAITING.clear()
        return hub_pass(checkpoints) if way == "pass" else name(checkpoints)

    assert look() == (0 if way == "pass" else 1)
    found = state_of(checkpoints)
    assert found[:7] == ("waiting", reason, False, False, None, None, None)
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", reason)
    assert hub_rows(checkpoints) == [("waiting", "hub", None, None)]
    assert events(checkpoints) == [("waiting", "guard", None), ("waiting", reason, None)]
    checkpoints.outbox.desk.hub.clock.advance(1)
    assert look() == 0
    assert state_of(checkpoints) == found  # the time of the row as well
    assert len(events(checkpoints)) == 2
    assert requests(checkpoints) == 0


def test_a_draft_nothing_holds_stays_a_draft_and_is_not_marked_ready_by_the_name(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[Any] = []
    monkeypatch.setattr(readying, "ordered", lambda *args, **_kwargs: recorded.append(args))
    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints)
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[:7] == ("waiting", "draft", False, False, None, None, None)
    assert recorded == []


def reason_by(checkpoints: Checkpoints, way: str, found: dict[str, Any]) -> str:
    """The reason the link shows once the hub's pass, the naming after a build or a device's report saw `found`."""
    hubdecide.WAITING.clear()
    if way == "report":
        return str(full(checkpoints, merge_item(found))[0]["reason"])
    if way == "pass":
        hub_pass(checkpoints)
    else:
        name(checkpoints)
    return str(state_of(checkpoints)[1])


UNMARKED = [
    # a person's hold no review comment ends: the condition of the merge is met, the Ready rule's is not
    ("held", False, "draft_hold"),
    ("no_writer", False, "ready_writer_unavailable"),
    ("ended", False, "ready_stopped"),
    ("ended", True, "ready_stopped"),
    ("ended_once", True, "draft"),  # the hub tries again
    ("ended_once", False, "draft"),
    ("last_runs", True, "draft"),  # the third try still waits for its write, or wrote
    ("last_runs", False, "draft"),  # another link of the pull request asked for it
    ("orphaned", True, "draft"),
    ("last_orphaned", False, "draft"),
]


@pytest.mark.parametrize("way", ["pass", "build", "report"])
@pytest.mark.parametrize(("case", "marked", "reason"), UNMARKED)
def test_a_finished_draft_the_hub_does_not_mark_ready_says_why(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, case: str, reason: str, way: str, *, marked: bool
) -> None:
    """Red before: each of them showed `draft`, whose next step says that the hub marks it ready."""
    orphaned = dict.fromkeys(("orphaned", "last_orphaned"), readying.ORPHANED)
    ended = {"ended": "failed", "ended_once": "failed", **orphaned}.get(case)
    tries = readying.MAX_ATTEMPTS if case in ("ended", "last_runs", "last_orphaned") else 1
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_options: readying.NOT_NOW)
    monkeypatch.setattr(readying, "writes_for", lambda _org: case != "no_writer")
    monkeypatch.setattr(readying, "failed", lambda *_args, **_options: ended)
    monkeypatch.setattr(readying, "attempts", lambda *_args, **_options: tries)
    ready(checkpoints)
    core_repo(checkpoints)
    if marked:
        checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET readied = head_key WHERE tag = %s", TAG)
    hold = {hubfacts.READY_HOLD: {"state": "held", "holder": 7, "else": "none", "ready": None}}
    found = facts(draft=True, **{**READ, **(hold if case == "held" else {})})
    finished(checkpoints, found)
    assert reason_by(checkpoints, way, found) == reason
    assert shown(checkpoints)["reason"] == reason
    assert ("waiting", reason, None) in events(checkpoints)


UNREAD: dict[str, dict[str, Any]] = {
    "ready hold": {hubfacts.READY_HOLD: {"state": "unavailable", "holder": None, "else": "unavailable"}},
    "ready hold of an older build": {hubfacts.READY_HOLD: None},
    "draft hold": {"draft_hold": "unavailable"},
    # without its policy every base counts as one of a release rule (`hubfacts`)
    "approval policy": {hubfacts.REVIEW2_MODEL_READ: False, "base_release_rule": True},
    # red before: `heavy_rows`, which says that runs are open or red
    "heavy rows": {checks.ROWS: "pending"},
}
"""What the hub could not read, on which its Ready rule refuses (`readying.refusal_of`)."""


@pytest.mark.parametrize("way", ["pass", "build", "report"])
@pytest.mark.parametrize("unread", UNREAD)
def test_a_draft_whose_hold_or_policy_does_not_read_promises_no_ready(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, unread: str, way: str
) -> None:
    """Red before: `draft`, whose next step says that the hub marks it ready, or a hold or release nobody named. What
    else holds the draft is shown first; once everything reads it is `draft` again."""
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_options: readying.NOT_NOW)
    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    ready(checkpoints)
    core_repo(checkpoints)
    steps = [
        ("heavy_rows", {**UNREAD[unread], **ROWS_OPEN}, FACTS),
        ("ready_unread", UNREAD[unread], OTHER_FACTS),
        ("draft", {}, THIRD_FACTS),
    ]
    for reason, changes, key in steps:
        found = facts(draft=True, facts_key=key, **{**READ, **changes})
        finished(checkpoints, found)
        assert reason_by(checkpoints, way, found) == reason
        assert shown(checkpoints)["reason"] == reason


@pytest.mark.parametrize("way", ["pass", "build", "report"])
def test_a_conflict_of_a_held_draft_is_named_before_its_checks(checkpoints: Checkpoints, way: str) -> None:
    """No light check starts during a conflict, so the step of the checks would never come. Red before: `checks`."""
    ready(checkpoints)
    core_repo(checkpoints)
    found = facts(draft=True, light_missing=True, **ROWS_OPEN)
    finished(checkpoints, found)
    desk = checkpoints.outbox.desk
    now = "UPDATE hub.core_pull SET mergeable = %s, mergeable_current = true WHERE number = %s"
    desk.execute(now, "conflict", NUMBER)
    assert reason_by(checkpoints, way, found) == "not_mergeable"
    assert shown(checkpoints)["reason"] == "not_mergeable"
    desk.execute(now, "clean", NUMBER)
    assert reason_by(checkpoints, way, found) == "checks"


def test_a_conflict_that_ended_is_not_shown_until_the_next_build(checkpoints: Checkpoints) -> None:
    """Without fresh facts the hold of the head stays shown, but a conflict only while the reader's row shows it."""
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.core_pull SET draft = true, mergeable = 'conflict', mergeable_current = true WHERE number = %s",
        NUMBER,
    )
    assert name(checkpoints) == 1
    desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")
    selfmerge._BOUND[0] = True
    unread = {**merge_item(None), "auto_merge": {"attempt": None}}
    assert full(checkpoints, unread)[0]["reason"] == "not_mergeable"
    desk.execute("UPDATE hub.core_pull SET mergeable = 'clean' WHERE number = %s", NUMBER)
    assert full(checkpoints, unread)[0]["reason"] == "draft"


# ---------------------------------------------------------------------------------------------------- the open pages


def listed(checkpoints: Checkpoints) -> Any:
    """The reason the lists show of the link: they read the row the job `contexts.link_states` stored."""
    query = "SELECT shown -> 'auto_merge' ->> 'reason' FROM hub.pr_link_state WHERE tag = %s"
    [(found,)] = checkpoints.outbox.desk.rows(query, TAG)
    return found


@pytest.mark.parametrize("way", ["pass", "build", "sweep"])
def test_a_changed_reason_reaches_the_open_pages_once_and_an_unchanged_one_never(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, woken: list[str], way: str
) -> None:
    """Two links of one organization: the job that stores the lists' rows is woken once, and once they are stored one
    frame goes out, so the page never reads the old row again. Red before: only a device's report did that, and it found
    the reason stored already."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    reason = "review2" if way == "sweep" else "heavy_rows"
    draft(checkpoints, **({"review2": "defects"} if way == "sweep" else ROWS_OPEN))
    if way == "sweep":
        unreviewed(checkpoints, "defects")  # no pass takes it: the sweep names what an earlier call left
    other_link(checkpoints, task, epoch=2, value="on")
    link_pass(checkpoints)
    assert listed(checkpoints) == "guard"
    hub = checkpoints.outbox.desk.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock)
    before = frames(published)
    woken.clear()

    def look() -> None:
        hub.clock.advance(1)
        hubdecide.WAITING.clear()
        if way == "pass":
            hub_pass(checkpoints)
        elif way == "build":
            name(checkpoints)
        else:
            hubdecide._unnamed(pull_of(checkpoints))
            hubdecide.sweep(context)

    look()
    assert checkpoints.outbox.desk.rows("SELECT reason FROM hub.auto_merge_state") == [(reason,)] * 2
    assert woken == [linkstates.JOB]
    assert (listed(checkpoints), frames(published)) == ("guard", before)  # nobody is told before the row is stored
    link_pass(checkpoints)
    assert (listed(checkpoints), frames(published)) == (reason, before + 1)
    look()
    link_pass(checkpoints)
    assert (woken, frames(published)) == ([linkstates.JOB], before + 1)


def test_a_ready_the_pass_keeps_is_pushed_when_the_link_shows_something_new(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_options: readying.RECORDED)
    switched(checkpoints, facts(**UNCLASSED, **READ, draft=True))
    woken.clear()
    linkstates.TELL.take()
    for _ in range(2):
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
        assert state_of(checkpoints)[:2] == ("waiting", "draft")
    assert woken == [linkstates.JOB]
    assert linkstates.TELL.take() == {(UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg)))}


def test_a_report_that_changes_the_reason_wakes_the_job_also_for_a_reason_named_before(
    checkpoints: Checkpoints, woken: list[str]
) -> None:
    """Red before: a reason the head had before is no event, so such a report woke nobody and only the timed pass showed
    it. A report that changes nothing tells nobody."""
    ready(checkpoints)
    core_repo(checkpoints)
    pages = {(UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg)))}
    full(checkpoints, merge_item(facts(draft=True, **{**READ, **ROWS_OPEN})))
    steps: list[tuple[str, dict[str, Any], str]] = [
        ("review2", {"review2": "defects"}, OTHER_FACTS),
        ("heavy_rows", ROWS_OPEN, THIRD_FACTS),
    ]
    for reason, changes, key in steps:
        woken.clear()
        linkstates.TELL.take()
        found = facts(draft=True, facts_key=key, **{**READ, **changes})
        assert full(checkpoints, merge_item(found))[0]["reason"] == reason
        assert (woken, linkstates.TELL.take()) == ([linkstates.JOB], pages)
        full(checkpoints, merge_item(found))
        assert linkstates.TELL.take() == set()


def test_a_kept_decision_shows_something_new_only_with_another_state_or_reason() -> None:
    answer = {"state": "waiting", "reason": "draft"}
    assert hubdecide._shows_new(None, answer)
    assert hubdecide._shows_new(store.State("waiting", "guard"), answer)
    assert not hubdecide._shows_new(store.State("waiting", "draft"), answer)


def test_an_error_keeps_the_names_for_the_next_sweep_and_tells_of_those_it_has(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """Red before: an error other than a lock lost every pull request the sweep had taken. Only the pull request of the
    failed link waits again."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    other_link(checkpoints, task, epoch=2, value="on")
    woken.clear()
    real, seen = hubdecide._name_one, []

    def fails(connection: Any, key: Any, now: Any) -> hubdecide.Told | None:
        seen.append(key)
        if len(seen) == 2:
            raise psycopg.errors.QueryCanceled("invented")
        return real(connection, key, now)

    monkeypatch.setattr(hubdecide, "_name_one", fails)
    pulls = [pull_of(checkpoints), (UUID(int=1), 1)]
    for pull in pulls:
        hubdecide._unnamed(pull)
    hub = checkpoints.outbox.desk.hub
    with pytest.raises(psycopg.errors.QueryCanceled):
        hubdecide._name_left(hub.pool, hub.clock)
    assert list(hubdecide._UNNAMED) == [pull_of(checkpoints)]
    assert woken == [linkstates.JOB]  # the first link is named, and its page learns of it
    assert hubdecide._name_left(hub.pool, hub.clock) == 1
    assert hubdecide._UNNAMED == {}


def reasons_of(checkpoints: Checkpoints) -> dict[int, str]:
    """The stored reason of each link, by its key epoch."""
    return dict(checkpoints.outbox.desk.rows("SELECT epoch, reason FROM hub.auto_merge_state"))


@pytest.mark.parametrize("way", ["build", "sweep"])
def test_a_lasting_error_at_one_link_hides_no_other(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """Red before: the first link failed each time, so the one after it was never named. The error is still raised."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    other_link(checkpoints, task, epoch=2, value="on")
    real = hubdecide._name_one

    def fails(connection: Any, key: Any, now: Any) -> hubdecide.Told | None:
        if key[1] == 1:
            raise psycopg.errors.QueryCanceled("invented")
        return real(connection, key, now)

    monkeypatch.setattr(hubdecide, "_name_one", fails)
    hub = checkpoints.outbox.desk.hub
    look = partial(name, checkpoints) if way == "build" else partial(hubdecide._name_left, hub.pool, hub.clock)
    if way == "sweep":
        hubdecide._unnamed(pull_of(checkpoints))
    for _ in range(2):
        with pytest.raises(psycopg.errors.QueryCanceled):
            look()
        assert reasons_of(checkpoints) == {1: "guard", 2: "heavy_rows"}
        assert list(hubdecide._UNNAMED) == [pull_of(checkpoints)]


@pytest.mark.parametrize("where", ["the link", "the links' read"])
def test_a_name_that_failed_after_a_build_is_tried_again_by_the_sweep(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """A failure that passes: the next sweep names the hold without another build. Red before: the pull request was
    forgotten, so its page kept the old reason until it changed again."""
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, review2="defects")
    unreviewed(checkpoints, "defects")  # no pass takes it: only the sweep's names reach it

    def fails(*_args: Any, **_named: Any) -> hubdecide.Told | None:
        raise psycopg.errors.QueryCanceled("invented")

    with monkeypatch.context() as broken:
        broken.setattr(hubdecide, "_name_one" if where == "the link" else "_name_links", fails)
        with pytest.raises(psycopg.errors.QueryCanceled):
            name(checkpoints)
    assert state_of(checkpoints)[1] == "guard"
    hub = checkpoints.outbox.desk.hub
    hubdecide.sweep(SimpleNamespace(pool=hub.pool, clock=hub.clock))
    assert state_of(checkpoints)[1] == "review2"
    assert hubdecide._UNNAMED == {}


def test_the_sweeps_leave_a_name_that_always_fails(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """At most `NAME_TRIES` errors of a link, then nothing is tried or logged until the pull request changes; a pool
    without a free connection uses no try up."""
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    hub = checkpoints.outbox.desk.hub
    errors: list[Exception] = [PoolTimeout("invented")] * 2
    errors += [psycopg.errors.QueryCanceled("invented")] * hubdecide.NAME_TRIES

    def fails(*_args: Any, **_named: Any) -> hubdecide.Told | None:
        raise errors.pop(0)

    with monkeypatch.context() as broken:
        broken.setattr(hubdecide, "_name_one", fails)
        with pytest.raises(PoolTimeout):
            name(checkpoints)
        while errors:
            assert list(hubdecide._UNNAMED) == [pull_of(checkpoints)]
            with pytest.raises((PoolTimeout, psycopg.errors.QueryCanceled)):
                hubdecide._name_left(hub.pool, hub.clock)
        assert hubdecide._UNNAMED == {}
        assert hubdecide._name_left(hub.pool, hub.clock) == 0
    assert name(checkpoints) == 1  # the next changed build names it


def test_without_a_free_connection_no_further_link_is_tried(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each further link would wait for a connection again; the next sweep names them."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    other_link(checkpoints, task, epoch=2, value="on")
    tried: list[Any] = []

    def busy(_connection: Any, key: Any, now: Any) -> hubdecide.Told | None:
        tried.append((key, now))
        raise PoolTimeout("invented")

    hub = checkpoints.outbox.desk.hub
    hubdecide._unnamed(pull_of(checkpoints))
    with monkeypatch.context() as patched:
        patched.setattr(hubdecide, "_name_one", busy)
        with pytest.raises(PoolTimeout):
            hubdecide._name_left(hub.pool, hub.clock)
    assert len(tried) == 1
    assert list(hubdecide._UNNAMED) == [pull_of(checkpoints)]
    assert hubdecide._name_left(hub.pool, hub.clock) == 2
    assert reasons_of(checkpoints) == {1: "heavy_rows", 2: "heavy_rows"}


def test_links_beyond_the_most_read_at_once_are_named_by_the_next_sweep(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: a link the limit cut off was forgotten. A pull request the links read went past is not kept."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    other_link(checkpoints, task, epoch=2, value="on")
    hub = checkpoints.outbox.desk.hub
    with monkeypatch.context() as patched:
        patched.setattr(hubdecide, "SCAN_LIMIT", 1)
        pulls = [(UUID(int=1), 1), pull_of(checkpoints)]
        assert hubdecide.name_waits(hub.pool, hub.clock, pulls) == 1
    assert reasons_of(checkpoints)[1] == "heavy_rows"
    assert reasons_of(checkpoints).get(2) != "heavy_rows"
    assert list(hubdecide._UNNAMED) == [pull_of(checkpoints)]
    assert hubdecide._name_left(hub.pool, hub.clock) == 1
    assert reasons_of(checkpoints) == {1: "heavy_rows", 2: "heavy_rows"}
    assert hubdecide._UNNAMED == {}


def test_a_head_and_reason_are_audited_once_whatever_comes_between(checkpoints: Checkpoints) -> None:
    """The reason goes and comes back, the hub starts again and a device reports: one row per head and reason. A new
    head is named anew."""
    ready(checkpoints)
    core_repo(checkpoints)
    asked = {"changes_requested": True}
    for found in ({**ROWS_OPEN, "facts_key": FACTS}, {**asked, "facts_key": OTHER_FACTS}, {**ROWS_OPEN}):
        draft(checkpoints, **found)
        assert name(checkpoints) == 1
    once = [("waiting", "guard", None), ("waiting", "heavy_rows", None), ("waiting", "changes_requested", None)]
    assert events(checkpoints) == once
    assert noted(checkpoints) == ["guard", "heavy_rows", "changes_requested"]
    hubdecide.WAITING.clear()  # a restart keeps the row alone
    hubdecide._UNNAMED.clear()
    store.SETTLED.clear()
    assert name(checkpoints) == 0
    [answer] = full(checkpoints, merge_item(facts(draft=True, **asked)))
    assert (answer["reason"], answer["tell"]) == ("changes_requested", None)
    assert events(checkpoints) == once
    draft(checkpoints, head_key=NEW_HEAD, facts_key=THIRD_FACTS, **ROWS_OPEN)
    assert name(checkpoints) == 1
    assert events(checkpoints) == [*once, ("waiting", "heavy_rows", None)]
    assert noted(checkpoints) == ["heavy_rows"]


@pytest.mark.parametrize(
    ("before", "head", "marks", "repeats"),
    [
        ("review2", HEAD, ["checks"], True),
        ("refused", HEAD, ["checks"], False),
        ("outdated", HEAD, ["checks"], False),
        ("outdated", HEAD, [store.OUTDATED, "checks"], True),  # the hub's own pass named it: no attempt ended
        ("read_failed", HEAD, ["checks"], False),
        ("review2", NEW_HEAD, ["checks"], False),
    ],
)
def test_a_report_audits_a_named_wait_again_only_after_an_attempt_or_a_failed_read(
    before: str, head: str, marks: list[str], *, repeats: bool
) -> None:
    """What ADR-695 (addendum of 2026-12-31) says of the audit rows of a head that waits for its checks again."""
    state = store.State(store.WAITING, before, head_key=head, noted=marks)
    assert store._repeats(state, HEAD, "checks") is repeats


def test_the_name_marks_no_notice_as_told(checkpoints: Checkpoints) -> None:
    """The hub names the red check; the device's next report still tells the task of it, once, and audits no second
    row."""
    ready(checkpoints)
    core_repo(checkpoints)
    red = facts(checks="failure", red_checks=True)
    finished(checkpoints, red)
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[6] is None
    [first] = full(checkpoints, merge_item(red))
    assert first["tell"] == {"event": "waiting", "reason": "checks", "code": None, "head_key": HEAD}
    [again] = full(checkpoints, merge_item(red))
    assert again["tell"] is None
    assert events(checkpoints) == [("waiting", "guard", None), ("waiting", "checks", None)]


def test_a_head_in_no_class_names_why(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, change_class="none")
    assert name(checkpoints) == 1
    assert (shown(checkpoints)["reason"], shown(checkpoints)["class_reason"]) == ("not_eligible", "no_class")
    assert noted(checkpoints) == ["guard", "not_eligible:no_class"]
    assert name(checkpoints) == 0


def test_a_refused_attempt_on_unchanged_facts_is_named_again(checkpoints: Checkpoints) -> None:
    """The reason of a refusal is hidden by a missing condition only while that condition is missing. The refusal is
    audited as such already, its notice stays kept for the device, and the same facts are never ordered again."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    finished(checkpoints, facts(guard="failure", facts_key=OTHER_FACTS))
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[:2] == ("waiting", "guard")
    finished(checkpoints, facts())
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[:2] == ("waiting", "refused")
    assert name(checkpoints) == 0
    assert [row[0] for row in hub_rows(checkpoints)] == ["ordered", "refused"]  # the guard: audited at this head before
    assert untold(checkpoints)["event"] == "refused"
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


def test_a_stopped_link_stays_stopped(checkpoints: Checkpoints) -> None:
    ident = handed(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET refusals = 2 WHERE tag = %s", TAG)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    before = state_of(checkpoints)
    assert before[:2] == ("stopped", "stopped")
    draft(checkpoints, **ROWS_OPEN)
    assert name(checkpoints) == 0
    assert state_of(checkpoints) == before
    # the end was that of the old head: a new one is decided anew, so it names its hold
    draft(checkpoints, head_key=NEW_HEAD, facts_key=THIRD_FACTS, **ROWS_OPEN)
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[:2] == ("waiting", "heavy_rows")


@pytest.mark.parametrize("nothing", ["complete", "off", "old", "hand_over_off", "named", "no_pull"])
def test_nothing_is_named_without_a_reason_to(checkpoints: Checkpoints, nothing: str) -> None:
    """A head that misses nothing is the pass's to order; a link set `off`, facts that are not fresh, a hub that hands
    nothing over, a pull request the pass has just named and an empty call name nothing."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    draft(checkpoints, **ROWS_OPEN)
    options: dict[str, Any] = {}
    if nothing == "complete":
        finished(checkpoints, facts())
    elif nothing == "off":
        assert setting(checkpoints, "off")[0] == 200
    elif nothing == "old":
        desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")
    elif nothing == "hand_over_off":
        policy.set_hand_over(False)
    elif nothing == "named":
        hubdecide._enter({pull_of(checkpoints): desk.hub.clock()}, desk.hub.clock())
        options["passed"] = True
    before = state_of(checkpoints)
    if nothing == "no_pull":
        assert hubdecide.name_waits(desk.hub.pool, desk.hub.clock, []) == 0
    else:
        assert name(checkpoints, **options) == 0
    assert state_of(checkpoints) == before
    assert hub_rows(checkpoints) == []


def test_a_link_removed_meanwhile_is_passed_over(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    hub = checkpoints.outbox.desk.hub
    with hub.pool.connection() as connection, connection.transaction():
        assert not hubdecide._name_one(connection, (str(checkpoints.outbox.desk.wg), 1, "gone"), hub.clock())


# ------------------------------------------------------------------------------------------------------ a held lock


@pytest.mark.parametrize("patient", [False, True])
@pytest.mark.parametrize("lock", ["audit", "link"])
def test_a_held_lock_leaves_the_name_to_the_next_sweep(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, lock: str, *, patient: bool
) -> None:
    """No lock is waited for: the pull request is remembered, and the next sweep names it, although no pass takes a
    pull request with a merge blocker of Review 2."""
    monkeypatch.setattr(hubdecide, "PATIENCE", (0.0, 0.0))
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, review2="defects")
    unreviewed(checkpoints, "defects")
    hub = checkpoints.outbox.desk.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock)
    with hub.pool.connection() as holder, holder.transaction():
        if lock == "audit":
            holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        else:
            holder.execute("SELECT 1 FROM hub.pr_link WHERE tag = %s FOR UPDATE", (TAG,))
        assert name(checkpoints, patient=patient) == 0
    assert state_of(checkpoints)[1] == "guard"
    assert list(hubdecide._UNNAMED) == [pull_of(checkpoints)]
    assert hubdecide.sweep(context) == 0
    assert state_of(checkpoints)[1] == "review2"
    assert hubdecide._UNNAMED == {}
    assert hubdecide._name_left(None, None) == 0  # nothing left: no statement


def test_the_names_that_wait_are_bounded_and_the_oldest_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hubdecide, "WAITING_MAX", 2)
    pulls = [(UUID(int=1), number) for number in (1, 2, 3)]
    for pull in pulls:
        hubdecide._unnamed(pull)
    assert list(hubdecide._UNNAMED) == pulls[1:]


# --------------------------------------------------------------------------------------------- beside the reader's row


def test_a_report_without_facts_neither_tells_nor_audits_its_reason_again(checkpoints: Checkpoints) -> None:
    """The hub had no facts of the head, and the task was told so; the hub named a hold since. Another report without
    facts shows its reason again, without a second notice and a second row."""
    ready(checkpoints)
    core_repo(checkpoints)
    [first] = full(checkpoints, merge_item(None))
    assert first["tell"]["reason"] == "not_read_yet"
    draft(checkpoints, **ROWS_OPEN)
    assert name(checkpoints) == 1
    said = [("waiting", "guard", None), ("waiting", "not_read_yet", None), ("waiting", "heavy_rows", None)]
    assert events(checkpoints) == said
    [again] = full(checkpoints, merge_item(None))
    assert (again["reason"], again["tell"]) == ("not_read_yet", None)
    assert events(checkpoints) == said


def test_an_earlier_reason_without_facts_is_news_again_after_another_one(checkpoints: Checkpoints) -> None:
    """`read_failed` told, a hold named, `read_throttled` told, `read_failed` again: each of the three is told and
    audited. Red before: the last one was silent, since the mark of the hub's name outlived the reason in between."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    fine = "UPDATE hub.core_repo SET read_error = NULL, reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL"
    held = (
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL,"
        " reader_reset_at = now() + interval '1 hour'"
    )
    failed = "UPDATE hub.core_repo SET read_error = 'forbidden'"

    def told() -> Any:
        [answer] = full(checkpoints, merge_item(None))
        return answer["tell"] and answer["tell"]["reason"]

    desk.execute(failed)
    assert told() == "read_failed"
    desk.execute(fine)
    draft(checkpoints, **ROWS_OPEN)
    assert name(checkpoints) == 1
    desk.execute(held)
    assert told() == "read_throttled"
    desk.execute(fine)
    desk.execute(failed)
    assert told() == "read_failed"
    assert told() is None
    reasons = ["guard", "read_failed", "heavy_rows", "read_throttled", "read_failed"]
    assert events(checkpoints) == [("waiting", reason, None) for reason in reasons]


@pytest.mark.parametrize(("reason", "changes"), [("heavy_rows", ROWS_OPEN), ("draft", {})])
def test_a_reason_without_facts_is_news_again_after_a_report_that_read_the_draft(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, reason: str, changes: dict[str, Any]
) -> None:
    """`read_failed` told, a hold named, a report without facts that shows the same hold, `read_failed` again: told and
    audited, as without the name. Red before: silent, since that report left the mark of the name."""
    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    failed = "UPDATE hub.core_repo SET read_error = 'forbidden'"
    desk.execute(failed)
    [first] = full(checkpoints, merge_item(None))
    assert first["tell"]["reason"] == "read_failed"
    desk.execute("UPDATE hub.core_repo SET read_error = NULL")
    draft(checkpoints, **changes)
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[1] == reason
    assert "read_failed" in noted(checkpoints)
    desk.execute("UPDATE hub.core_pull SET draft = true WHERE number = %s", NUMBER)
    desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")
    selfmerge._BOUND[0] = True
    same_head = {**merge_item(None), "auto_merge": {"attempt": None}}
    [same] = full(checkpoints, same_head)
    assert (same["reason"], same["tell"]) == (reason, None)
    assert "read_failed" not in noted(checkpoints)
    desk.execute(failed)
    [again] = full(checkpoints, same_head)
    assert (again["reason"], again["tell"]["reason"]) == ("read_failed", "read_failed")
    [silent] = full(checkpoints, same_head)
    assert silent["tell"] is None
    assert events(checkpoints) == [("waiting", each, None) for each in ("guard", "read_failed", reason, "read_failed")]


def test_what_held_the_draft_stays_shown_until_its_facts_are_built_again(checkpoints: Checkpoints) -> None:
    """The reader's row knows only that the pull request is a draft: it replaces the hold of the same head never, that
    of another head at once."""
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints, **ROWS_OPEN)
    assert name(checkpoints) == 1
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_pull SET draft = true WHERE number = %s", NUMBER)
    desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")
    selfmerge._BOUND[0] = True
    before = state_of(checkpoints)
    [same] = full(checkpoints, {**merge_item(None), "auto_merge": {"attempt": None}})
    assert (same["reason"], state_of(checkpoints)) == ("heavy_rows", before)
    [other] = full(checkpoints, merge_item(None))  # another head, without facts
    assert other["reason"] == "draft"


# --------------------------------------------------------------------------------------------- an order taken back

RED: dict[str, Any] = facts(checks="failure", red_checks=True, facts_key=OTHER_FACTS)
"""The finished head with a check that failed since: a report tells the task of it."""
RED_TOLD = {"event": "waiting", "reason": "checks", "code": None, "head_key": HEAD}


def freeze(checkpoints: Checkpoints, *, frozen: bool = True) -> None:
    """The organization's merges are frozen, or not any more."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, now())"
        " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
        checkpoints.outbox.desk.org,
        frozen,
        checkpoints.scene.admin.id,
    )


def taken_back(checkpoints: Checkpoints) -> None:
    """A device's report ordered the finished head during a freeze, and the hub took the order back."""
    ready(checkpoints)
    core_repo(checkpoints)
    freeze(checkpoints)
    found = facts()
    finished(checkpoints, found)
    [answer] = full(checkpoints, merge_item(found))
    assert (answer["state"], answer["reason"], answer["tell"]) == ("waiting", "outdated", None)


def key_of(checkpoints: Checkpoints) -> store.Key:
    return str(checkpoints.outbox.desk.wg), 1, TAG


def row_of(checkpoints: Checkpoints) -> store.State:
    """The link's state as a decision locks it."""
    with checkpoints.outbox.desk.hub.pool.connection() as connection, connection.transaction():
        found = store._locked(connection, key_of(checkpoints))
    assert found is not None
    return found


def said_of(checkpoints: Checkpoints, found: dict[str, Any]) -> tuple[Any, Any]:
    """The reason and the notice of a device's report on the facts `found`."""
    [answer] = full(checkpoints, merge_item(found))
    return answer["reason"], answer["tell"]


@pytest.mark.parametrize("way", ["pass", "build"])
def test_the_name_moves_no_decision_out_of_a_freeze(checkpoints: Checkpoints, way: str) -> None:
    """A link whose order the hub took back rests during the freeze: no report decides or tells anything, the first one
    after it does. Red before: the hub named the red check, so the next report decided and told during the freeze."""
    taken_back(checkpoints)
    before, audited = state_of(checkpoints), events(checkpoints)
    finished(checkpoints, RED)
    assert reason_by(checkpoints, way, RED) == "outdated"
    assert state_of(checkpoints) == before
    assert said_of(checkpoints, RED) == ("outdated", None)
    assert (state_of(checkpoints), events(checkpoints)) == (before, audited)
    freeze(checkpoints, frozen=False)
    assert said_of(checkpoints, RED) == ("checks", RED_TOLD)
    assert said_of(checkpoints, RED) == ("checks", None)
    assert events(checkpoints) == [*audited, ("waiting", "checks", None)]


@pytest.mark.parametrize("way", ["pass", "build"])
def test_a_reason_named_before_the_next_freeze_moves_no_decision_into_it(checkpoints: Checkpoints, way: str) -> None:
    """The hub names the red check between two freezes: the row still says that the last decision took an order back, so
    the second freeze holds the reports as it would have held them without the name."""
    taken_back(checkpoints)
    freeze(checkpoints, frozen=False)
    finished(checkpoints, RED)
    assert reason_by(checkpoints, way, RED) == "checks"
    assert noted(checkpoints) == ["guard", "checks", store.OUTDATED]
    freeze(checkpoints)
    assert said_of(checkpoints, RED) == ("checks", None)
    assert state_of(checkpoints)[6] is None
    freeze(checkpoints, frozen=False)
    assert said_of(checkpoints, RED) == ("checks", RED_TOLD)
    assert noted(checkpoints) == ["guard", "checks"]
    assert events(checkpoints) == [("waiting", "guard", None), ("waiting", "checks", None)]


@pytest.mark.parametrize("way", ["pass", "build"])
def test_a_new_head_is_decided_and_named_during_the_freeze(checkpoints: Checkpoints, way: str) -> None:
    taken_back(checkpoints)
    found = {**RED, "head_key": NEW_HEAD, "facts_key": THIRD_FACTS}
    finished(checkpoints, found)
    assert reason_by(checkpoints, way, found) == "checks"
    assert not store._taken_back(row_of(checkpoints))
    assert said_of(checkpoints, found) == ("checks", {**RED_TOLD, "head_key": NEW_HEAD})


@pytest.mark.parametrize("held", ["frozen", "busy"])
def test_a_reason_that_no_longer_holds_goes_although_nothing_is_ordered(checkpoints: Checkpoints, held: str) -> None:
    """The check of the head passed, and a freeze or a busy pull request keeps the order: red before, the old reason
    stayed for as long as that lasted. No audit row, since no attempt ended, and the next pass writes nothing; the link
    is no order taken back for that, so a report during the freeze decides as before."""
    ready(checkpoints)
    core_repo(checkpoints)
    assert said_of(checkpoints, RED) == ("checks", RED_TOLD)
    audited = events(checkpoints)
    finished(checkpoints, facts(facts_key=THIRD_FACTS))
    desk = checkpoints.outbox.desk
    if held == "frozen":
        freeze(checkpoints)
    with desk.hub.pool.connection() as holder, holder.transaction():
        if held == "busy":
            lock = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))"
            holder.execute(lock, (f"{desk.org}:dfxswiss/agent#{NUMBER}",))
        assert hub_pass(checkpoints) == 0
        found = state_of(checkpoints)
        assert found[:2] == ("waiting", "outdated")
        desk.hub.clock.advance(1)
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
        assert state_of(checkpoints) == found
    assert (events(checkpoints), requests(checkpoints)) == (audited, 0)
    assert store.OUTDATED in (noted(checkpoints) or [])
    if held == "frozen":
        assert said_of(checkpoints, facts(changes_requested=True))[0] == "changes_requested"
        return
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 1
    assert store.OUTDATED not in (noted(checkpoints) or [])


@pytest.mark.parametrize("back", [False, True], ids=["a wait", "an order taken back"])
def test_no_name_changes_whether_an_order_was_taken_back(checkpoints: Checkpoints, *, back: bool) -> None:
    """Over the hub's names one after the other: the only question a decision asks of the stored reason
    (`store._taken_back`) is answered as after the last decision, whatever is shown."""
    if back:
        taken_back(checkpoints)
        freeze(checkpoints, frozen=False)
    else:
        ready(checkpoints)
        core_repo(checkpoints)
    for reason in ("checks", "outdated", "executor_unavailable", "outdated", "checks", "executor_unavailable"):
        checkpoints.outbox.desk.hub.clock.advance(1)
        freeze(checkpoints, frozen=reason == "outdated")
        if reason == "executor_unavailable":
            policy.set_hand_over(True, writable=frozenset[str])
        else:
            policy.set_hand_over(True)
        finished(checkpoints, RED if reason == "checks" else facts())
        assert reason_by(checkpoints, "pass", {}) == reason
        found = row_of(checkpoints)
        assert store._taken_back(found) is back
        assert (store.OUTDATED in (found.noted or ())) is ((reason == "outdated") is not back)


@pytest.mark.parametrize(("named", "written"), [("checks", "review2"), ("checks", "outdated"), ("outdated", "review2")])
def test_a_mark_a_previous_hub_left_beside_its_own_reason_says_nothing(
    checkpoints: Checkpoints, named: str, written: str
) -> None:
    """A hub before the column `noted`, back after a rollback, writes its reason and leaves the mark of the name. Red
    before: the mark turned the answer of that hub's decision round until the next decision with facts."""
    if named == "checks":
        taken_back(checkpoints)
        freeze(checkpoints, frozen=False)
        finished(checkpoints, RED)
    else:
        ready(checkpoints)
        core_repo(checkpoints)
        freeze(checkpoints)
        finished(checkpoints, facts())
    policy.set_hand_over(True)
    assert reason_by(checkpoints, "pass", {}) == named
    assert store.OUTDATED in noted(checkpoints)
    assert store._taken_back(row_of(checkpoints)) is (named == "checks")
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET reason = %s WHERE tag = %s", written, TAG)
    assert store._taken_back(row_of(checkpoints)) is (written == "outdated")


def test_a_named_obstacle_of_the_hand_over_is_decided_in_full_by_the_next_report(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer cannot write for the organization: the pass names it with one audit row. The decision it undid is
    remembered nowhere, although the named row has its time and its reason (`store.SETTLED`)."""
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(True, writable=frozenset[str])
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:2] == ("waiting", "executor_unavailable")
    assert hub_rows(checkpoints) == [("waiting", "hub", None, None)]
    assert key_of(checkpoints) not in store.SETTLED
    decisions = counted_decisions(monkeypatch)
    assert said_of(checkpoints, facts()) == ("executor_unavailable", None)
    assert len(decisions) == 1
    assert len(hub_rows(checkpoints)) == 1


def test_what_held_a_draft_stays_shown_without_the_mark_of_its_name(checkpoints: Checkpoints) -> None:
    """A report without facts decides, so the order taken back before the hub's name is used up."""
    taken_back(checkpoints)
    freeze(checkpoints, frozen=False)
    draft(checkpoints, facts_key=OTHER_FACTS, **ROWS_OPEN)
    assert name(checkpoints) == 1
    assert noted(checkpoints) == ["guard", "heavy_rows", store.OUTDATED]
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_pull SET draft = true WHERE number = %s", NUMBER)
    desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")
    selfmerge._BOUND[0] = True
    [answer] = full(checkpoints, {**merge_item(None), "auto_merge": {"attempt": None}})
    assert answer["reason"] == "heavy_rows"
    assert noted(checkpoints) == ["guard", "heavy_rows"]


@pytest.mark.parametrize(
    ("shows", "reason", "left"),
    [
        ("checks", "draft", ["checks", "draft"]),
        ("draft", "draft", ["checks"]),
        ("checks", "not_read_yet", ["checks"]),
        ("checks", "read_failed", ["checks"]),
    ],
)
def test_a_decision_without_facts_drops_the_mark(shows: str, reason: str, left: list[str]) -> None:
    state = store.State(store.WAITING, shows, noted=["checks", store.OUTDATED])
    decision = store.Decision(state, [])
    store._without_facts(decision, state, reason, {})
    assert decision.state is not None
    assert (decision.state.reason, decision.state.noted) == (reason, left)


def test_the_same_draft_without_facts_uses_the_marks_of_the_name_up() -> None:
    state = store.State(store.WAITING, "draft", noted=["checks", "read_failed", store.OUTDATED])
    decision = store.Decision(state, [])
    store._without_facts(decision, state, "draft", {})
    assert decision.state is not None
    assert (decision.state.noted, decision.events, decision.waiting) == (["checks"], [], None)


@pytest.mark.parametrize("cause", ["stale", "disputed"])
def test_the_mark_beside_a_wait_for_the_constraints_is_found_with_its_cause(cause: str) -> None:
    """The wait is noted with its cause, so the mark right behind it says what the last decision left: an order taken
    back stays one while the hub's name shows why the workgroup's constraints hold the merge."""
    noted = store._with_mark(["checks"], store._wait_key(store.CONSTRAINTS_UNJUDGED, cause))
    state = store.State(store.WAITING, store.CONSTRAINTS_UNJUDGED, detail=wg_kept.told(cause), noted=noted)
    assert store._taken_back(state)
    assert not store._taken_back(replace(state, noted=["checks"]))
    assert not store._taken_back(replace(state, reason="checks", detail=None))


def test_a_marked_wait_for_the_hand_over_is_never_remembered(checkpoints: Checkpoints) -> None:
    """During a freeze a report leaves the marked row as it is: that is no decision to skip the next one by."""
    now, key = checkpoints.outbox.desk.hub.clock(), key_of(checkpoints)
    state = store.State(store.WAITING, "out_of_scope", noted=["out_of_scope", store.OUTDATED])
    store.SETTLED[key] = ("an earlier one",)
    built: Any = SimpleNamespace(built_at=now)
    link: Any = None
    store._settle(key, state, now, link, built)
    assert key not in store.SETTLED


# ----------------------------------------------------------------------------------------------- right after a build


def test_a_changed_build_names_the_hold_of_a_pull_request_no_pass_takes(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real path of the reader: no device reported the link yet, so there is no state of it before the first
    name."""
    scene = Scene(checkpoints, monkeypatch)
    kept(checkpoints)
    policy.set_hand_over(True)
    scene.run(draft_built(review2="defects"))
    assert state_of(checkpoints)[:2] == ("waiting", "review2")
    changed(scene, title="Another title")
    scene.run(draft_built(review2="clean", **ROWS_OPEN))
    assert state_of(checkpoints)[:2] == ("waiting", "heavy_rows")
    assert hub_rows(checkpoints) == [("waiting", "hub", None, None)] * 2
    assert requests(checkpoints) == 0


def built_job(*, changed: bool, unbuilt: bool) -> Any:
    pull = SimpleNamespace(repo_id=UUID(int=3), number=7, full_name="o/r", changed=changed, unbuilt=unbuilt)
    return SimpleNamespace(pull=pull)


@pytest.mark.parametrize(
    ("changed", "unbuilt", "repaired", "named"),
    [(True, False, False, 1), (False, True, False, 1), (False, False, True, 1), (False, False, False, 0)],
)
def test_only_news_of_a_pull_request_is_named(
    monkeypatch: pytest.MonkeyPatch, *, changed: bool, unbuilt: bool, repaired: bool, named: int
) -> None:
    """A renewed build says what the one before said, so it costs no statement."""
    calls: list[Any] = []
    monkeypatch.setattr(hubdecide, "name_waits", lambda _pool, _clock, pulls, **how: calls.append((pulls, how)))
    context, state = SimpleNamespace(pool=None, clock=None), SimpleNamespace(undecided=None)
    job = built_job(changed=changed, unbuilt=unbuilt)
    hubfacts._reason(context, state, job, passed=True, repaired=repaired)  # type: ignore[arg-type]
    assert calls == [([(UUID(int=3), 7)], {"patient": False, "passed": True})] * named


def test_a_name_that_fails_ends_no_build(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The first failure is kept, so the job still shows it at its end."""
    failures = [RuntimeError("first"), RuntimeError("second")]
    left = list(failures)

    def fails(*_args: Any, **_named: Any) -> int:
        raise left.pop(0)

    monkeypatch.setattr(hubdecide, "name_waits", fails)
    context, state = SimpleNamespace(pool=None, clock=None), SimpleNamespace(undecided=None)
    for _ in failures:
        job = built_job(changed=True, unbuilt=False)
        hubfacts._reason(context, state, job, passed=False, repaired=False)  # type: ignore[arg-type]
    assert state.undecided is failures[0]
    assert [record.getMessage() for record in caplog.records] == ["pulls.facts reason of o/r#7 failed"] * 2


# --------------------------------------------------------------------------------------------------- the light checks

GREEN: dict[str, Any] = {"red_checks": False}


@pytest.mark.parametrize(
    ("found", "is_open"),
    [
        (GREEN, False),
        ({}, True),  # nobody knows
        ({"red_checks": True}, True),
        ({**GREEN, checks.RUNNING: True}, True),
        ({**GREEN, "light_missing": True}, True),
        # while the rows are not green the light checks speak for themselves
        ({"red_checks": True, checks.LIGHT_ALONE: {"red": False, "checks": "success"}}, False),
        ({"red_checks": True, checks.LIGHT_ALONE: {"red": False, "checks": "none"}}, False),
        ({**GREEN, checks.LIGHT_ALONE: {"red": False, "checks": "pending"}}, True),
        ({**GREEN, checks.LIGHT_ALONE: {"red": True, "checks": "failure"}}, True),
        ({**GREEN, checks.LIGHT_ALONE: {}}, True),
        ({**GREEN, checks.LIGHT_ALONE: {"red": False, "checks": "none"}, "light_missing": True}, True),
        # what an ignored check leaves of them comes first
        (
            {
                checks.LIGHT_ALONE: {"red": True, "checks": "failure"},
                check_details.KEY: {ignores.LIGHT_KEY: {"red": False, "checks": "success"}},
            },
            False,
        ),
        ({**GREEN, check_details.KEY: {ignores.LIGHT_KEY: None}}, False),
        ({**GREEN, check_details.KEY: None}, False),
    ],
)
def test_the_light_checks_are_open_while_one_is_red_runs_or_is_missing(found: dict[str, Any], is_open: bool) -> None:
    assert hubfacts.light_open(found) is is_open
