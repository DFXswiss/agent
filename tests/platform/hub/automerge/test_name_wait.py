"""U-HUB-automerge (ADR-695, addendum of 2026-12-31): the hub names why a link waits by itself - in its own pass and
right after a build that changed the facts (`hubdecide.name_waits`, `store.name_wait`) -, and changes nothing else.

Red on the old state: the hub's pass rolled a decision that is only a wait back with its reason, so the shown reason
changed only with a device's report, and a finished draft showed `draft`, whatever kept the hub from marking it ready
(eight pull requests on 2026-12-31)."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import check_details, hubdecide, hubfacts, ignores, selfmerge, store
from agent_hub.automerge.rules import checks
from agent_hub.merging import policy
from agent_hub.operations import readying
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import (
    FACTS,
    HEAD,
    NEW_HEAD,
    OTHER_FACTS,
    THIRD_FACTS,
    events,
    facts,
    full,
    merge_item,
    ready,
    setting,
    shown,
)
from tests.platform.hub.automerge.test_executor_handover import core_repo, kept
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_hubdecide_again import end, handed, untold
from tests.platform.hub.automerge.test_hubfacts_lifecycle import Scene
from tests.platform.hub.automerge.test_hubfacts_told import changed, draft_built
from tests.platform.hub.automerge.test_selfmerge import pull_of, unreviewed
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG

ROWS_OPEN: dict[str, Any] = {checks.ROWS: checks.OPEN}
"""The rows of the heavy runs are open."""


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    before = selfmerge._BOUND[0]
    yield
    selfmerge._BOUND[0] = before
    policy.set_hand_over(False)
    policy.configure()


def draft(checkpoints: Checkpoints, **changes: Any) -> None:
    """The hub's facts of the link's head: a draft with both reviews clean and these changes."""
    finished(checkpoints, facts(draft=True, **changes))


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
    ready(checkpoints)
    core_repo(checkpoints)
    draft(checkpoints)
    assert name(checkpoints) == 1
    assert state_of(checkpoints)[:7] == ("waiting", "draft", False, False, None, None, None)
    assert recorded == []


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
