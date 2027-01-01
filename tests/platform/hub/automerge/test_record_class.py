"""U-HUB-automerge (docs/platform/pull-request-records.md, "With the record deciding"; ADR-1276, ADR-1316 P5): the
auto-merge class confirmed by the counted review records of the head and a person's draft hold ended by the Review 1
record of exactly the head while the switch `records_decide` is on, decided without a database - the facts build's
class (`hubfacts.head_class`) and hold (`rules.draft_hold.held_since`, `hubfacts._guarded_facts`), the values of the
review columns (`review_columns.confirmations`, `confirmed_class`, `released`) and the decisions that take them
(`review_columns.reviews_of`, `hubfacts.facts_of`, `engine.inputs_of`, `executor._still_pending`). The review columns
themselves on PostgreSQL are `tests/platform/hub/automerge/test_visual_carry.py`. The file is listed in
`tests/platform/light-consistency.json`."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.automerge.conditions import Conditions, Facts
from agent_hub.automerge.rules import draft_hold, guard, paths
from agent_hub.automerge.rules.guard_reviews import RateLimited
from agent_hub.crypto.encoding import format_time
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import engine
from agent_hub.merging import executor, policy
from agent_hub.merging.policy import Pinned
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.automerge.rules import test_guard_reviews_parity as guard_cases
from tests.platform.hub.automerge.rules.test_rules_read_parity import GuardRead
from tests.platform.hub.mergepolicy.corpus import NOW, REPOS, feature_facts

REPO = "dfxswiss/agent"
HEAD = "a" * 40
BUGFIX = "Auto-merge class: bugfix"
CONFIRMED = "Auto-merge class confirmed: bugfix"
CLASSES = json.dumps({"schema": paths.CLASSES_SCHEMA, "classes": {"tests": {"paths": ["tests/**"]}}})
"""The trusted `.github/auto-merge.json` of the default branch: the class `tests` takes every path below `tests/`."""
FIXED = [{"filename": "src/agent_hub/example.py"}, {"filename": "tests/platform/test_example.py"}]
"""A fix with its test: the paths a declared `bugfix` passes on (`declared.bugfix_reason`)."""
UNTESTED = [{"filename": "src/agent_hub/example.py"}]
TESTS_ONLY = [{"filename": "tests/platform/test_example.py"}]
UNCONFIRMED = {"change_class": "none", "class_check": "class_unconfirmed"}
OWED = {**UNCONFIRMED, review_columns.CLASS_OWED: "bugfix"}
"""The class facts a build of the switch keeps for a declared `bugfix` whose mechanical checks hold."""


def columns(
    first: str | None, second: str | None, *, held: tuple[bool, bool] = (True, True), at: datetime | None = None
) -> tuple[Any, ...]:
    """The review columns of two clean runs (`review_columns.COLUMNS`) whose records confirm `first` and `second`;
    `held` the `on_head` of each run (False: a record of another head); `at` the time of the Review 1 record of exactly
    the head (None: none counts)."""
    return ("no_defect", held[0], "no_defect", held[1], first, second, at)


@pytest.mark.parametrize(
    ("given", "owed", "expected"),
    [
        (columns("bugfix", "bugfix"), "bugfix", "bugfix"),
        (columns("feature_off", "feature_off"), "feature_off", "feature_off"),
        (columns("bugfix", "feature_off"), "bugfix", None),  # the two runs differ
        (columns("bugfix", None), "bugfix", None),  # Review 2's record confirms none
        (columns(None, "bugfix"), "bugfix", None),  # Review 1's record confirms none
        (columns("bugfix", "bugfix"), "feature_off", None),  # both confirm another class than the text declares
        (columns("bugfix", "bugfix", held=(True, False)), "bugfix", None),  # Review 2 of another head
        (columns("bugfix", "bugfix", held=(False, True)), "bugfix", None),  # Review 1 of another head
        (columns("refactor", "refactor"), "refactor", None),  # no class of the closed list
        (columns("bugfix", "bugfix"), None, None),  # the build owes none (switch off, or no declared class)
        (("no_defect", True, "no_defect", True), "bugfix", None),  # columns without the classes
    ],
)
def test_a_class_holds_only_when_both_counted_records_of_the_head_confirm_it(
    given: tuple[Any, ...], owed: str | None, expected: str | None
) -> None:
    assert review_columns.confirmed_class(owed, given) == expected
    assert review_columns.confirmed_class(owed, None) is None


def test_the_confirmations_are_the_classes_of_the_runs_that_count() -> None:
    assert review_columns.confirmations(columns("bugfix", "feature_off")) == ("bugfix", "feature_off")
    assert review_columns.confirmations(columns("bugfix", "tests", held=(False, True))) == (None, "tests")
    assert review_columns.confirmations(columns(None, None)) == (None, None)
    assert review_columns.confirmations(("no_defect", True, "no_defect", True)) == (None, None)
    # the reviews themselves are the first four values, as before the classes
    assert review_columns.words(columns("bugfix", None, held=(True, False))) == ("clean", "missing")


OWING = feature_facts(REPOS[0], review1="missing", review2="missing", **OWED)
"""The facts a build of the switch keeps for a declared `bugfix` whose mechanical checks hold, before the records."""


@pytest.mark.parametrize(
    "given",
    [columns("bugfix", None), columns("bugfix", "feature_off"), columns("bugfix", "bugfix", held=(True, False))],
)
def test_the_decision_takes_the_class_from_the_same_records_as_the_reviews(given: tuple[Any, ...]) -> None:
    found = review_columns.reviews_of(OWING, columns("bugfix", "bugfix"))
    assert (found.review1, found.review2, found.change_class, found.class_check) == ("clean", "clean", "bugfix", None)
    unconfirmed = review_columns.reviews_of(OWING, given)
    assert (unconfirmed.change_class, unconfirmed.class_check) == ("none", "class_unconfirmed")
    # a build without the switch owes nothing: the records change no class it decided from the comments
    built = dataclasses.replace(OWING, class_owed=None)
    assert review_columns.reviews_of(built, columns("bugfix", "bugfix")).change_class == "none"


def stored(facts: Facts, **kept_facts: Any) -> dict[str, Any]:
    """`facts` as the build keeps them (`hubfacts.keep`), with the further kept facts `kept_facts`."""
    data = {
        **dataclasses.asdict(facts),
        "head_at": format_time(NOW),
        "merge_methods": ["squash"],
        "heavy_rows_v2": "success",
    }
    data.update(kept_facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    return data


def kept(reviews: tuple[Any, ...], facts: Facts = OWING) -> hubfacts.Kept:
    """The kept facts `facts` (`OWING`) as the build keeps them (`hubfacts.keep`), with the review columns `reviews`."""
    return hubfacts.Kept(UUID(int=1), 7, HEAD, stored(facts), True, reviews=reviews)


@pytest.mark.parametrize("records", [False, True])
def test_the_link_s_decision_confirms_the_owed_class_only_with_the_switch(records: bool) -> None:
    """`hubfacts.facts_of`: with the switch the class the build owes holds once the review columns confirm it, and the
    facts key follows it; without, the kept facts decide as built (`none`, `class_unconfirmed`)."""
    confirmed = hubfacts.facts_of(kept(columns("bugfix", "bugfix")), Conditions(), records=records)
    missing = hubfacts.facts_of(kept(columns("bugfix", None)), Conditions(), records=records)
    expected = ("bugfix", None) if records else ("none", "class_unconfirmed")
    assert (confirmed.change_class, confirmed.class_check) == expected
    assert (missing.change_class, missing.class_check) == ("none", "class_unconfirmed")
    assert (confirmed.facts_key != missing.facts_key) is records


class Read:
    """The build's reads of the class: the trusted classes file, nothing else (a declared `bugfix` reads no switch)."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        self.paths.append(path)
        return CLASSES if path == hubfacts.CLASSES_PATH else None

    async def get(self, path: str, params: Any = None) -> Any:
        raise AssertionError(path)


def classed(body: str, files: list[dict[str, Any]], bodies: tuple[str | None, str | None]) -> dict[str, Any]:
    """`hubfacts.head_class` of a pull request with the text `body`, the changed `files` and the review comments
    `bodies`; it reads the trusted classes file and nothing else."""
    pull = {"body": body, "base": {"sha": "b" * 40}}
    read = Read()
    found = asyncio.run(
        hubfacts.head_class(read, REPO, pull, HEAD, "develop", files=files, migration_files=False, bodies=bodies)
    )
    assert read.paths == [hubfacts.CLASSES_PATH]
    return found


@pytest.mark.parametrize("records", [False, True])
def test_the_build_owes_the_class_to_the_records_only_with_the_switch(
    monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    """Off, the build's class is the one from before the switch: confirmed by the counted comments, else
    `class_unconfirmed`. On, no comment confirms anything: a declared class whose mechanical checks hold is kept as
    `none` with `class_unconfirmed` and the class it owes."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    commented = {"change_class": "bugfix", "class_check": None}
    assert classed(BUGFIX, FIXED, (CONFIRMED, CONFIRMED)) == (OWED if records else commented)
    assert classed(BUGFIX, FIXED, (None, None)) == (OWED if records else UNCONFIRMED)
    # a class that does not hold on its paths owes nothing, in both states
    untested = {"change_class": "none", "class_check": "bugfix_without_test"}
    assert classed(BUGFIX, UNTESTED, (CONFIRMED, CONFIRMED)) == untested
    # no declared class, or a class the paths decide, owes nothing either
    assert classed("No class.", FIXED, (CONFIRMED, CONFIRMED)) == {"change_class": "none", "class_check": None}
    assert classed(BUGFIX, TESTS_ONLY, (None, None)) == {"change_class": "tests", "class_check": None}


# ---------------------------------------------------------------------------------------------- the draft hold

HELD_AT = "2026-12-18T11:00:00Z"
"""The time a person set the pull request to draft, one hour before `NOW`."""
HELD = datetime(2026, 12, 18, 11, 0, tzinfo=NOW.tzinfo)
TIMELINE = [
    {"event": "convert_to_draft", "id": 1, "created_at": HELD_AT, "actor": {"type": "User", "login": "dev", "id": 5}}
]
"""The issue timeline newest first: a person's draft hold at `HELD_AT`."""


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        (HELD + timedelta(minutes=1), True),  # the Review 1 record of the head is newer than the hold
        (HELD - timedelta(minutes=1), False),  # the hold is newer than the record
        (HELD, False),  # strictly newer, as the comment had to be
        (None, False),  # no Review 1 record of exactly the head (none, or of another head)
    ],
)
def test_the_review1_record_of_the_head_ends_an_older_hold(at: datetime | None, expected: bool) -> None:
    assert review_columns.released(HELD_AT, columns(None, None, at=at)) is expected
    assert draft_hold.released(HELD_AT, at) is expected


def test_no_hold_time_or_no_value_ends_nothing() -> None:
    newer = HELD + timedelta(minutes=1)
    assert not review_columns.released(None, columns(None, None, at=newer))  # a build without the switch
    assert not review_columns.released("not a time", columns(None, None, at=newer))
    assert not review_columns.released(HELD_AT, None)
    assert not review_columns.released(HELD_AT, ("no_defect", True, "no_defect", True, None, None))  # six values
    assert not review_columns.released(HELD_AT, (*columns(None, None)[:6], format_time(newer)))  # no time value


HOLDING = dataclasses.replace(feature_facts(REPOS[0], draft_hold="held"), draft_held_at=HELD_AT)
"""The facts a build of the switch keeps for a person's hold that holds: `held` with its time."""


@pytest.mark.parametrize(
    ("facts", "at", "expected"),
    [
        (HOLDING, HELD + timedelta(minutes=1), "none"),
        (HOLDING, HELD - timedelta(minutes=1), "held"),
        (HOLDING, None, "held"),
        (dataclasses.replace(HOLDING, draft_held_at=None), HELD + timedelta(minutes=1), "held"),  # built off
        (dataclasses.replace(HOLDING, draft_hold="unavailable"), HELD + timedelta(minutes=1), "unavailable"),
    ],
)
def test_the_decision_ends_the_hold_by_the_review1_record_of_the_head(
    facts: Facts, at: datetime | None, expected: str
) -> None:
    found = review_columns.reviews_of(facts, columns(None, None, at=at))
    assert (found.draft_hold, found.review1, found.review2) == (expected, "clean", "clean")


@pytest.mark.parametrize("records", [False, True])
def test_the_link_s_decision_ends_the_hold_only_with_the_switch(records: bool) -> None:
    """`hubfacts.facts_of`: with the switch a hold older than the Review 1 record of the head ends and the facts key
    follows; without, the kept hold decides as built."""
    newer = hubfacts.facts_of(
        kept(columns(None, None, at=HELD + timedelta(minutes=1)), HOLDING), Conditions(), records=records
    )
    older = hubfacts.facts_of(
        kept(columns(None, None, at=HELD - timedelta(minutes=1)), HOLDING), Conditions(), records=records
    )
    assert (newer.draft_hold, older.draft_hold) == ("none" if records else "held", "held")
    assert (newer.facts_key != older.facts_key) is records


def test_with_the_switch_no_comment_ends_the_hold_and_the_hold_keeps_its_time() -> None:
    """`draft_hold.held_since` (the switch on) against `draft_hold.draft_hold` (off, unchanged): a newer Review 1
    comment of the head ends the hold only off; on, the hold stays with the person's time for the record."""
    comment = {"head": HEAD, "first_head": HEAD, "first_created_at": "2026-12-18T11:30:00Z"}
    assert draft_hold.draft_hold(TIMELINE, guard_user_id=0, draft=True, **comment) == "none"
    assert draft_hold.held_since(TIMELINE, guard_user_id=0, draft=True) == ("held", HELD_AT)
    bot_ready = [{"event": "ready_for_review", "id": 2, "created_at": HELD_AT, "actor": {"type": "Bot"}}]
    assert draft_hold.held_since(bot_ready, guard_user_id=0, draft=True) == ("pending", None)
    assert draft_hold.held_since([], guard_user_id=0, draft=True) == ("none", None)
    assert draft_hold.held_since(None, guard_user_id=0, draft=True) == ("unavailable", None)
    assert draft_hold.held_since([{"event": 3}], guard_user_id=0, draft=True) == ("unavailable", None)


def test_the_build_keeps_the_hold_s_time_only_from_a_guard_of_the_switch() -> None:
    """`hubfacts._guarded_facts`: a guard asked without `records` (the switch off, or a guard of another form) gives
    the facts from before the switch; a guard of the switch adds the hold's time."""
    before = SimpleNamespace(draft_hold="held", review2="clean", ready_hold={"state": "held"})
    expected = {"draft_hold": "held", "review2": "clean", hubfacts.READY_HOLD: {"state": "held"}}
    assert hubfacts._guarded_facts(before) == expected
    assert hubfacts._guarded_facts(SimpleNamespace(**vars(before), held_at=None)) == expected
    switched = SimpleNamespace(**vars(before), held_at=HELD_AT)
    assert hubfacts._guarded_facts(switched) == {**expected, review_columns.HELD_AT: HELD_AT}


TIMELINE_PATH = f"/repos/{guard_cases.REPO}/issues/{guard_cases.NUMBER}/timeline"


def guarded(timeline: object, *, records: bool) -> guard.Guarded:
    """`guard.guarded` of the guard's pull request of `guard_cases` on GitHub's answers with the issue timeline
    `timeline` (oldest first, as GitHub pages it) and no review comment."""
    head = guard_cases.HEAD
    read = GuardRead(guard_cases.Api({TIMELINE_PATH: timeline}))
    pull = guard_cases.pull(head, True)
    return asyncio.run(guard.guarded(read, guard_cases.REPO, guard_cases.NUMBER, pull, head, records=records))


@pytest.mark.parametrize("records", [False, True])
def test_the_guard_keeps_the_hold_s_time_only_with_the_switch(records: bool) -> None:
    """Defect 2 of Review 2 at cbf135fb, through the real guard: a person's draft hold and no review comment hold in
    both states; only with the switch does the guard name the time the person set it (`draft_hold.held_since`)."""
    found = guarded(TIMELINE, records=records)
    assert (found.draft_hold, found.held_at) == ("held", HELD_AT if records else None)
    assert found.ready_hold["state"] == "held"
    assert guarded([], records=records).draft_hold == "none"


class Raising:
    """A timeline whose iteration fails with `error`, as a read that breaks while it pages."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def __iter__(self) -> Iterator[Any]:
        raise self.error


def test_the_guard_of_the_switch_raises_a_rate_limit_and_fails_closed_on_a_failing_timeline() -> None:
    """Defect 2 of Review 2 at cbf135fb: with the switch the guard re-raises a held read of the timeline as the hub's
    `rate_limited`, and `draft_hold.held_since` re-raises `RateLimited` from the timeline's iteration and reads any
    other failure of it as `unavailable`, as `draft_hold.draft_hold` does."""
    with pytest.raises(GitHubAppError) as raised:
        guarded(guard_cases.RateLimit(), records=True)
    assert raised.value.code == "rate_limited"
    with pytest.raises(RateLimited):
        draft_hold.held_since(Raising(RateLimited()), guard_user_id=guard.NO_GUARD, draft=True)
    failing = Raising(RuntimeError("an answer the guard's code does not expect"))
    assert draft_hold.held_since(failing, guard_user_id=guard.NO_GUARD, draft=True) == ("unavailable", None)
    off = draft_hold.draft_hold(failing, guard_user_id=0, draft=True, head=HEAD, first_head="", first_created_at="")
    assert off == "unavailable"


DIVERGING = [
    {
        "event": "ready_for_review",
        "created_at": "2026-12-18T11:10:00Z",
        "actor": {"type": "User", "login": "dev", "id": 5},
    },
    *TIMELINE,
]
"""Newest first: a person's `ready_for_review` without an event ID after the person's draft hold at `HELD_AT`."""


def test_the_two_readings_of_a_timeline_with_an_incomplete_ready_differ() -> None:
    """Defect 1 of Review 2 at cbf135fb: the guard's reading skips the Ready without an event ID and keeps the hold,
    which a newer Review 1 comment of the head ends without the switch; the Ready rule's reading takes the Ready and
    holds nothing. So the Ready rule's reading never shows whether a comment ended auto-merge's hold."""
    later = "2026-12-18T11:30:00Z"
    assert draft_hold.held_since(DIVERGING, guard_user_id=0, draft=False) == ("held", HELD_AT)
    ended = draft_hold.draft_hold(
        DIVERGING, guard_user_id=0, draft=False, head=HEAD, first_head=HEAD, first_created_at=later
    )
    assert ended == "none"
    assert draft_hold.ready_hold(DIVERGING)["state"] == "none"


# ---------------------------------------------------------------------------------------------- built without it

MARKED = {review_columns.BUILT: True}
BY_COMMENT = stored(feature_facts(REPOS[0], change_class="bugfix"))
"""Kept facts a build without the switch made for a `bugfix` the review comments confirmed: no mark, no owed class."""
ENDED_BY_COMMENT = stored(feature_facts(REPOS[0]), ready_hold={"state": "held"})
"""Kept facts a build without the switch made for a person's hold that only a newer Review 1 comment ended: no hold
for auto-merge, while the Ready rule's reading of the same timeline still holds."""
READY_UNREAD = stored(feature_facts(REPOS[0]), ready_hold={"state": "none", "holder": 5, "else": "none", "ready": None})
"""Review 2 of cbf135fb, defect 1: a person's older draft event, a newer `ready_for_review` of a person without an event
ID - which the guard's reading skips and the Ready rule's takes - and a later Review 1 comment of the head. The build
without the switch kept no hold (the comment ended it) and the Ready rule's reading no hold either (the Ready ended
it): nothing in the Ready rule's reading shows the comment, only the Review 1 the comment gave."""
UNREVIEWED = stored(feature_facts(REPOS[0], review1="missing"))
"""Kept facts without a counted first run of the head: no comment can have ended a hold."""


def fresh_row(facts: dict[str, Any]) -> tuple[Any, ...]:
    """The columns `hubfacts.fresh` reads of facts built for the head just now by a reader that reads."""
    return (HEAD, HEAD, facts, None, NOW, NOW, None, "polling", None, None)


@pytest.mark.parametrize(
    ("facts", "waits"),
    [
        (BY_COMMENT, True),
        (ENDED_BY_COMMENT, True),
        ({**BY_COMMENT, **MARKED}, False),  # a build of the switch reads no comment
        ({**ENDED_BY_COMMENT, **MARKED}, False),
        (READY_UNREAD, True),  # the Ready rule's reading shows no hold, the Review 1 a comment gave may have ended one
        ({**READY_UNREAD, **MARKED}, False),
        (UNREVIEWED, False),  # the class of the paths and no counted first run: nothing a comment decided
        (stored(feature_facts(REPOS[0], draft_hold="held"), ready_hold={"state": "held"}), False),  # still held
    ],
)
def test_with_the_switch_facts_a_comment_may_have_decided_wait_for_the_next_build(
    facts: dict[str, Any], waits: bool
) -> None:
    """`hubfacts.fresh` (D1 of Review 1 at 86add989, defect 1 of Review 2 at cbf135fb): facts of a build without the
    switch stay fresh for `MAX_AGE_S`; while the switch is on those that may carry a class a comment confirmed, or no
    hold beside a Review 1 a comment gave, are not fresh, so the decision waits for the next build; off, nothing
    changes."""
    assert hubfacts.fresh(fresh_row(facts), NOW) is True
    assert hubfacts.fresh(fresh_row(facts), NOW, records=True) is not waits
    assert review_columns.comment_decided(facts) is waits


def test_a_build_marks_its_facts_only_with_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review_columns, "_BOUND", [False])
    assert review_columns.mark() == {}
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    assert review_columns.mark() == MARKED


def executor_row(facts: dict[str, Any], reviews: tuple[Any, ...]) -> tuple[Any, ...]:
    """The merge executor's row of the switch `records_decide` (`engine._ROW_RECORDED`): the request's origin, the
    default branch, the head ref, the heads, the kept facts of the head built just now with their checks read, the
    reader that reads, the repository and the number, then the review columns."""
    reads = (None, NOW, NOW, None, "polling", None, None)
    return (decide.ORIGIN, "develop", "feature", HEAD, HEAD, facts, True, *reads, UUID(int=1), 7, *reviews)


def test_the_executor_merges_on_no_class_and_ends_no_hold_a_comment_decided() -> None:
    """D1 of Review 1 at 86add989: facts built without the switch and decided with it give the assessment no facts
    (`not_read_yet`) - no merge on a class the comments confirmed, no hold ended by a comment only - and facts built
    with the switch decide as before: the class holds by the records, the hold ends by the newer Review 1 record."""
    request = Pinned("", REPO, 7, "develop", HEAD, engine.VERSION, 0, origin=decide.ORIGIN, person=False)
    newer = HELD + timedelta(minutes=1)
    for facts in (BY_COMMENT, ENDED_BY_COMMENT):
        found, _origin = engine.inputs_of(
            executor_row(facts, columns("bugfix", "bugfix", at=newer)), request, NOW, records=True
        )
        assert (found.facts, found.unread) == (None, "not_read_yet")
    # defect 1 of Review 2 at cbf135fb: no Review 1 record newer than the hold (an older one, or none) ends nothing
    for at in (HELD - timedelta(minutes=1), None):
        found, _origin = engine.inputs_of(
            executor_row(READY_UNREAD, columns(None, None, at=at)), request, NOW, records=True
        )
        assert (found.facts, found.unread) == (None, "not_read_yet")
    owing = stored(feature_facts(REPOS[0], **OWED), **MARKED)
    holding = stored(HOLDING, **MARKED)
    confirmed, _origin = engine.inputs_of(executor_row(owing, columns("bugfix", "bugfix")), request, NOW, records=True)
    ended, _origin = engine.inputs_of(executor_row(holding, columns(None, None, at=newer)), request, NOW, records=True)
    assert confirmed.facts is not None
    assert ended.facts is not None
    assert (confirmed.facts.change_class, confirmed.facts.class_check, ended.facts.draft_hold) == (
        "bugfix",
        None,
        "none",
    )


class Probe:
    """A connection whose one statement (`executor._waiting`) finds the reader's row of the request's pinned state with
    `facts` kept for the head just now, and no head of the base (the hub does not list it, `hubfacts.at_tip`)."""

    def __init__(self, facts: dict[str, Any]) -> None:
        self.found = (True, *fresh_row(facts), None)

    def execute(self, _statement: str, _params: object = None) -> Probe:
        return self

    def fetchone(self) -> tuple[Any, ...]:
        return self.found


@pytest.mark.parametrize("records", [False, True])
def test_a_request_waits_quietly_for_the_build_of_the_switch(records: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """`executor._still_pending` (hint of Review 1 at 49d91d32): while the switch is on, a request that waits for facts
    keeps waiting on facts a comment may have decided, instead of being claimed and requeued on every pass; facts of a
    build of the switch end the wait; off, the probe judges as before."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    monkeypatch.setattr(executor, "_authority", lambda *_args: None)
    row: list[Any] = [None] * 25
    row[executor.ORG], row[executor.REPO], row[executor.NUMBER] = UUID(int=2), REPO, 7
    row[executor.BASE], row[executor.HEAD], row[executor.CREATED] = "develop", HEAD, NOW
    row[executor.REASON], row[executor.CANCEL] = policy.FACTS_PENDING, False
    decided = {**BY_COMMENT, **MARKED}
    # GitHub had not computed the merge state: the request waits with either switch (ADR-3487)
    kept = (BY_COMMENT, decided, {**decided, hubfacts.MERGEABLE_UNREAD: True})
    probes = [cast(Any, Probe(facts)) for facts in kept]
    assert [executor._still_pending(probe, tuple(row), NOW) for probe in probes] == [records, False, True]


class Links:
    """A connection whose read (`hubfacts._KEPT_MANY_RECORDED`, after `hubfacts._NO_JIT`) finds `rows`."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def execute(self, _statement: str, _params: object = None) -> Links:
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


def link_row(tag: str, facts: dict[str, Any], *, in_scope: bool) -> tuple[Any, ...]:
    """The row of `hubfacts._KEPT_MANY_RECORDED` of a link whose pull request has `facts` built for the head just now
    by a reader that reads, in a repository in scope or not, without review records of the head."""
    reads = (None, NOW, NOW, None, "polling", None, None)
    pull = (UUID(int=1), 7, HEAD, HEAD, facts, True)
    return (str(UUID(int=3)), 1, tag, *pull, *reads, [], REPO, "develop", in_scope, *columns(None, None, at=None))


def test_out_of_scope_the_comments_decide_on_facts_of_a_build_without_the_switch() -> None:
    """D4 of Review 1 at 3ff319f8: `hubfacts.kept_many` with the switch on applies `review_columns.comment_decided`
    only where the records decide, in a repository in scope (`store` decides with records only there): out of scope
    the unmarked facts of a build without the switch stay fresh, and the decision takes the class the comments
    confirmed and the end of the hold a newer Review 1 comment gave, as before the switch; in scope they wait for the
    next build; off, both are fresh."""
    rows = [
        link_row(tag, facts, in_scope=in_scope)
        for tag, facts, in_scope in (
            ("class-in", BY_COMMENT, True),
            ("class-out", BY_COMMENT, False),
            ("hold-in", ENDED_BY_COMMENT, True),
            ("hold-out", ENDED_BY_COMMENT, False),
        )
    ]
    connection = cast(Any, Links(rows))
    keys = [(str(UUID(int=3)), 1, str(row[2])) for row in rows]
    on = hubfacts.kept_many(connection, keys, NOW, records=True)
    assert sorted(tag for _wg, _epoch, tag in on) == ["class-out", "hold-out"]
    assert len(hubfacts.kept_many(connection, keys, NOW)) == len(rows)
    by_class = hubfacts.facts_of(on[keys[1]], Conditions())  # out of scope: `store` decides without the records
    ended = hubfacts.facts_of(on[keys[3]], Conditions())
    assert (by_class.change_class, by_class.class_check, ended.draft_hold) == ("bugfix", None, "none")
