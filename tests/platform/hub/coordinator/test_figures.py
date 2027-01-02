"""U-HUB-coordinator: the figures of the pull request process as a pure function over stored rows
(`agent_hub.coordinator.figures`): small invented histories with known figures, with and without the mode. Times are
minutes after `START`."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any, ClassVar
from uuid import UUID

import pytest

from agent_hub.coordinator import failing, figures, machine, store
from agent_hub.coordinator.figures import Change, Check, Outside, Pull, Review, Start, Step, Task
from agent_hub.coordinator.light import STATUS
from agent_hub.pulls.derive import APART

START = datetime(2026, 12, 1, 8, tzinfo=UTC)
EMPTY, FIRST, SECOND = "0" * 40, "a" * 40, "b" * 40
HUB = {"github_waits": figures.hub_waits(0, None)}
NOTHING = {"median": None, "p90": None, "max": None, "left_out": 0}


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


END = at(600)


def _check(head: str, began: float, ended: float | None, conclusion: str | None = "success") -> Check:
    return Check(head, "ci", conclusion, at(began), None if ended is None else at(ended))


def _led_pull(**changes: Any) -> Pull:
    """Published after 10 minutes, one Review 1 with defects, one fix, merged after 110."""
    known: dict[str, Any] = {
        "name": "invented-org/invented-core#41",
        "number": 41,
        "created": at(0),
        "head": SECOND,
        "merged": at(110),
        "closed": at(110),
        "changes": (
            Change(at(10), "head", EMPTY, FIRST),
            Change(at(60), "head", FIRST, SECOND),
            Change(at(110), "merged"),
        ),
        "reviews": (
            Review(at(40), 1, FIRST, "defects", started=at(12)),
            Review(at(80), 1, SECOND, "no_defect", started=at(62)),
            Review(at(100), 2, SECOND, "no_defect", started=at(82)),
        ),
        "checks": (_check(SECOND, 81, 95),),
    }
    return Pull(**{**known, **changes})


STEPS = (
    Step(at(10), "review_1", "review_1", FIRST),
    Step(at(11), "review_1", delivery=True),
    Step(at(40), "fixing", "fixing", FIRST),
    Step(at(60), "review_1", "review_1", SECOND),
    Step(at(80), "review_2", "review_2", SECOND),
    Step(at(100), "checks"),
    Step(at(100), "checks", reason="merge_pending"),
)


def _led(pull: Pull | None = None, steps: tuple[Step, ...] = STEPS, **more: Any) -> Task:
    return Task("task-led", mode=True, pulls=(pull or _led_pull(),), steps=steps, **more)


def _alone(**changes: Any) -> Task:
    """A task without the mode: a Review 1 by a comment, merged without a Review 2 and without checks."""
    known: dict[str, Any] = {
        "name": "invented-org/invented-core#42",
        "number": 42,
        "created": at(0),
        "head": FIRST,
        "merged": at(90),
        "reviews": (Review(at(30), 1, FIRST, "no_defect", record=False),),
    }
    return Task("task-alone", mode=False, pulls=(Pull(**{**known, **changes}),), turns=3)


def _compute(*tasks: Task, until: datetime = END) -> dict[str, Any]:
    return figures.compute(tasks, until, HUB)


def _all(*tasks: Task, until: datetime = END) -> dict[str, Any]:
    found: dict[str, Any] = _compute(*tasks, until=until)["all"]["figures"]
    return found


def _one(value: float) -> dict[str, Any]:
    return {"count": 1, "median": value, "p90": value, "max": value, "not_measured": None, "left_out": 0}


def _none(why: str, left: int = 0) -> dict[str, Any]:
    return {**NOTHING, "count": None, "not_measured": why, "left_out": left}


def _some(count: int, **more: Any) -> dict[str, Any]:
    return {**NOTHING, "count": count, "not_measured": None, **more}


def test_a_led_pull_request_has_every_figure() -> None:
    found = _compute(_led(turns=4, replaced=1, waits=((2, 30), (1, 45))))
    assert found["all"] == {
        "tasks": 1,
        "pulls": 1,
        "figures": {
            "review_start": _one(120),
            "merge": _one(6000),
            "fix_merge": _one(3000),
            "waits": _some(0),
            "doubled": _some(0),
            "repeated": _some(0),
            "skipped": _some(0),
            "permitted": _some(0),
            "lost": _some(0),
            "jobs_at_once": _some(4, max=1),
            "jobs_told_again": _some(0),
            "sessions_replaced": _some(1),
            "prompts": {**_one(4), "count": 4},
            "github_waits": _some(3, max=45),
        },
    }
    assert found["mode"] == found["all"]
    assert found["no_mode"] is None
    assert (found["items"], found["items_left_out"], found["hub"]) == ([], 0, HUB)
    [alone] = found["tasks"]
    assert (alone["task"], alone["mode"], alone["outside"], alone["cut"]) == ("task-led", True, 0, [])
    assert alone["figures"] == found["all"]["figures"]


def test_without_the_mode_every_long_time_is_a_wait_and_the_modes_figures_are_not_measured() -> None:
    found = _compute(_alone())
    shown = found["all"]["figures"]
    assert shown["review_start"] == _none("not_stored", 1)  # a comment names no session
    assert shown["merge"] == _one(5400)
    assert shown["waits"] == {**_one(0), "count": 2, "median": 2700, "p90": 3600, "max": 3600}
    for name in ("lost", "jobs_at_once", "jobs_told_again"):
        assert shown[name] == _none("no_mode"), name
    assert shown["skipped"]["count"] == 1
    skipped, longest, shorter = found["items"]
    assert (skipped["kind"], skipped["what"], skipped["head"]) == ("skipped", "merge", FIRST)
    assert skipped["missing"] == ["review_2", "checks"]
    assert (longest["kind"], longest["pull"], longest["seconds"]) == ("wait", "invented-org/invented-core#42", 3600)
    assert (longest["at"], shorter["at"]) == ("2026-12-01T08:30:00.000Z", "2026-12-01T08:00:00.000Z")


def test_both_groups_stand_beside_each_other() -> None:
    found = _compute(_led(), _alone())
    assert (found["all"]["tasks"], found["mode"]["tasks"], found["no_mode"]["tasks"]) == (2, 1, 1)
    assert found["mode"]["figures"]["merge"] == _one(6000)
    assert found["no_mode"]["figures"]["merge"] == _one(5400)
    assert found["all"]["figures"]["merge"] == {**_one(0), "count": 2, "median": 5700, "p90": 6000, "max": 6000}
    assert [task["task"] for task in found["tasks"]] == ["task-led", "task-alone"]


def test_without_a_pull_request_nothing_is_measured() -> None:
    found = _compute(Task("idle", mode=True, outside=(Outside(7, at(-900)),), turns=2, cut=("github_waits",)))
    shown = found["all"]["figures"]
    names = set(figures.OF_PULLS) - {"jobs_at_once"}
    assert {name: shown[name] for name in names} == dict.fromkeys(names, _none("no_pull"))
    assert shown["prompts"] == _none("no_pull", 1)
    assert (found["tasks"][0]["outside"], found["tasks"][0]["cut"]) == (1, ["github_waits"])


def test_an_unnamed_wait_is_found_and_a_named_one_is_not() -> None:
    """The coordinator names nothing, then only that it knows no reason; its reason and its job name a wait."""
    unnamed = (*STEPS[:3], Step(at(60), "review_1"), *STEPS[4:])
    assert _all(_led(steps=unnamed))["waits"] == _one(18 * 60)  # from the start of the review at 62
    assert failing.STEP_FAILED in figures.UNNAMED  # a decision that fails says nothing about the wait
    for reason in sorted(figures.UNNAMED):
        silent = (*STEPS[:3], Step(at(60), "review_1", reason=reason), *STEPS[4:])
        assert _all(_led(steps=silent))["waits"]["count"] == 1, reason
    named = (*STEPS[:3], Step(at(60), "review_1", reason="review_running"), *STEPS[4:])
    assert _all(_led(steps=named))["waits"]["count"] == 0
    # without any row the time from the review to the fix and the reviews themselves are waits
    assert _all(_led(steps=()))["waits"]["count"] == 4


def test_exactly_ten_minutes_are_no_wait() -> None:
    pull = _led_pull(merged=at(20), closed=None, changes=(), reviews=(), checks=(_check(SECOND, 10, 10),))
    assert _all(Task("t", mode=False, pulls=(pull,)))["waits"]["count"] == 0


def test_a_doubled_job_is_found_but_not_its_repeated_reason() -> None:
    again = Step(at(65), "review_1", "review_1", SECOND)
    late = Step(at(66), "review_1", "review_1", SECOND, reason="undelivered")
    found = _compute(_led(steps=(*STEPS[:4], again, late, *STEPS[4:])))
    assert found["all"]["figures"]["doubled"]["count"] == 1
    assert found["all"]["figures"]["jobs_told_again"]["count"] == 1
    [item] = found["items"]
    assert (item["kind"], item["what"], item["head"], item["count"]) == ("doubled", "job_review_1", SECOND, 2)
    assert item["at"] == "2026-12-01T09:05:00.000Z"


AGAIN = Step(at(76), "review_1", "review_1", SECOND)
GIVEN = Step(at(61), "review_1", delivery=True)


@pytest.mark.parametrize(
    ("between", "kind"),
    [
        ((GIVEN, AGAIN), "repeated"),  # 15 minutes after the delivery the machine orders the job again
        ((GIVEN, Step(at(75), "review_1", "review_1", SECOND)), "doubled"),  # a minute earlier it does not
        # the session that had the job ended, and the hub started one for the new job
        (
            (
                GIVEN,
                Step(at(65), "review_1", "review_1", SECOND),
                Step(at(66), "review_1", "review_1", SECOND, reason=figures.SESSION_ENDED),
            ),
            "repeated",
        ),
        ((Step(at(62), "checks"), Step(at(65), "review_1", "review_1", SECOND)), "repeated"),  # nobody had taken it
        ((GIVEN, Step(at(62), "checks"), Step(at(65), "review_1", "review_1", SECOND)), "doubled"),
        ((AGAIN,), "doubled"),  # it still waited for its delivery
        # the delivery is the one of the job that replaced it: nobody had taken the first
        (
            (
                Step(at(62), "fixing", "fix_checks", SECOND),
                Step(at(63), "fixing", delivery=True),
                Step(at(65), "review_1", "review_1", SECOND),
            ),
            "repeated",
        ),
    ],
)
def test_a_job_ordered_again_on_purpose_is_no_double(between: tuple[Step, ...], kind: str) -> None:
    found = _compute(_led(steps=(*STEPS[:4], *between, *STEPS[4:])))
    shown = found["all"]["figures"]
    assert (shown["repeated"]["count"], shown["doubled"]["count"]) == ((1, 0) if kind == "repeated" else (0, 1))
    [item] = [item for item in found["items"] if item["kind"] in {"repeated", "doubled"}]
    assert (item["kind"], item["what"], item["head"], item["count"]) == (kind, "job_review_1", SECOND, 2)


@pytest.mark.parametrize(
    ("before", "after", "kind"),
    [
        ("light", "light_findings", "repeated"),
        ("light", "light", "doubled"),
        (None, "light", "doubled"),  # an older row names no cause
    ],
)
def test_a_job_for_another_cause_is_no_double(before: str | None, after: str, kind: str) -> None:
    fixes = (
        Step(at(66), "fixing", "fix_checks", SECOND, cause=before),
        Step(at(68), "fixing", "fix_checks", SECOND, cause=after),
    )
    [item] = _compute(_led(steps=(*STEPS[:4], GIVEN, *fixes, *STEPS[4:])))["items"]
    assert (item["kind"], item["what"], item["count"]) == (kind, "job_fix_checks", 2)


@pytest.mark.parametrize(
    ("job", "reason", "kind"),
    [
        (machine.HAND_BACK, failing.STEP_FAILED, "repeated"),  # its kept state was given up, so it is given once more
        (machine.HAND_BACK, "review_running", "doubled"),
        (machine.HAND_BACK, None, "doubled"),
        ("review_1", failing.STEP_FAILED, "doubled"),  # only a hand-back is given again for it
    ],
)
def test_a_hand_back_given_again_after_its_state_was_given_up_is_no_double(
    job: str, reason: str | None, kind: str
) -> None:
    """Nobody took the first one, and no other step or job stands between the two."""
    between = () if reason is None else (Step(at(62), "handed_back", reason=reason),)
    steps = (Step(at(61), "handed_back", job, SECOND), *between, Step(at(77), "handed_back", job, SECOND))
    found = _compute(_led(steps=steps))["items"]
    [item] = [item for item in found if item["kind"] in {"repeated", "doubled"}]
    assert (item["kind"], item["what"], item["head"], item["count"]) == (kind, f"job_{job}", SECOND, 2)


def test_the_cause_of_a_job_is_what_it_is_for() -> None:
    def cause(kind: str, **facts: Any) -> str | None:
        return store._cause(machine.Order(UUID(int=1), kind, SECOND, at(0), **facts))

    assert cause(machine.REVIEW_1) is None
    assert cause(machine.WRITE_BACK, reason=machine.LABEL_CI) == machine.LABEL_CI
    assert cause(machine.FIX_CHECKS) == "light"
    assert cause(machine.FIX_CHECKS, reason=machine.ROWS_OPEN) == "rows_open"
    assert cause(machine.FIX_CHECKS, findings=True) == cause(machine.FIX_CHECKS, comment_id=7) == "light_findings"
    assert cause(machine.FIX_CHECKS, notice=True) == "light_notice"
    one, two = ("suite-one", "no reason"), ("suite-two", "no reason")
    refused = cause(machine.FIX_CHECKS, refused=(one, two))
    assert refused is not None
    assert refused.startswith("light_refused_")
    assert "suite" not in refused
    assert refused == cause(machine.FIX_CHECKS, refused=(two, one))
    assert refused != cause(machine.FIX_CHECKS, refused=(one,))
    longest = cause(machine.FIX_CHECKS, reason=machine.ROWS_OPEN, findings=True, notice=True, refused=(one,))
    assert longest is not None
    assert len(longest) <= 64  # the contract's bound


def test_the_reason_of_a_started_session_is_the_stores() -> None:
    assert figures.SESSION_ENDED == store.SESSION_ENDED


STARTED = Start(at(81), SECOND, "ci.yml")


@pytest.mark.parametrize(
    ("changes", "repeated", "doubled"),
    [
        ({"restarts": ((SECOND, at(90.5)),)}, 1, 0),  # the hub's record is a moment later than GitHub's second
        ({"restarts": ((SECOND, at(80)),)}, 0, 1),  # it was the start before
        ({"restarts": ((SECOND, at(95)),)}, 0, 1),
        ({"restarts": ((FIRST, at(89)),)}, 0, 1),  # of another head
        ({"starts": (STARTED, Start(at(90), SECOND, "ci.yml"), Start(at(91), SECOND, "ci.yml"))}, 0, 1),
        # one record explains one start
        (
            {
                "starts": (STARTED, Start(at(90), SECOND, "ci.yml"), Start(at(90.2), SECOND, "ci.yml")),
                "restarts": ((SECOND, at(90.5)),),
            },
            1,
            1,
        ),
    ],
)
def test_a_further_start_the_hub_recorded_is_no_double(changes: dict[str, Any], repeated: int, doubled: int) -> None:
    known = {"starts": (STARTED, Start(at(90), SECOND, "ci.yml")), **changes}
    shown = _all(_led(_led_pull(**known)))
    assert (shown["repeated"]["count"], shown["doubled"]["count"]) == (repeated, doubled)


@pytest.mark.parametrize(
    ("by_hub", "opened", "kind"), [(True, 85, "repeated"), (False, 85, "doubled"), (True, 80, "doubled")]
)
def test_the_hubs_order_after_a_reopening_is_no_double(by_hub: bool, opened: float, kind: str) -> None:
    pull = _led_pull(
        starts=tuple(Start(at(minute), SECOND, "one", ordered=True, hub=by_hub) for minute in (81, 90)),
        changes=(*_led_pull().changes[:2], Change(at(opened), "reopened"), _led_pull().changes[2]),
    )
    [item] = _compute(_led(pull))["items"]
    assert (item["kind"], item["what"]) == (kind, "start_one")


def test_a_review_again_after_one_with_defects_and_its_session_are_on_purpose() -> None:
    first, _clean, second = _led_pull().reviews
    again = (Review(at(70), 1, SECOND, "defects"), Review(at(80), 1, SECOND, "no_defect"))
    found = _compute(_led(_led_pull(reviews=(first, *again, second))))["items"]
    assert [(item["kind"], item["what"]) for item in found] == [("repeated", "review_1")]
    # the job came again on purpose, so its second session is one as well; a third one is a double
    steps, sessions = (*STEPS[:4], GIVEN, AGAIN, *STEPS[4:]), (at(62), at(77), at(82))
    found = _compute(_led(_led_pull(review_sessions=sessions), steps))["items"]
    assert [(item["kind"], item["what"]) for item in found] == [
        ("repeated", "job_review_1"),
        ("repeated", "review_session"),
    ]
    found = _compute(_led(_led_pull(review_sessions=(*sessions, at(83))), steps))["items"]
    assert [(item["kind"], item["what"]) for item in found if "session" in item["what"]] == [
        ("doubled", "review_session"),
        ("repeated", "review_session"),
    ]


@pytest.mark.parametrize(
    ("changes", "what"),
    [
        ({"reviews": (*_led_pull().reviews, Review(at(101), 2, SECOND, "no_defect"))}, "review_2"),
        ({"review_sessions": (at(12), at(13), at(62), at(82))}, "review_session"),
        ({"starts": (Start(at(81), SECOND, "ci.yml"), Start(at(82), SECOND, "ci.yml"))}, "start_ci.yml"),
        ({"changes": (*_led_pull().changes, Change(at(110), "merged"))}, "merge"),
    ],
)
def test_every_other_doubled_step_is_found(changes: dict[str, Any], what: str) -> None:
    [item] = _compute(_led(_led_pull(**changes)))["items"]
    assert (item["kind"], item["what"], item["count"]) == ("doubled", what, 2)


@pytest.mark.parametrize(
    "changes",
    [
        # the comment of a record, and orders that name their checks beside the runs of one file
        {"reviews": (*_led_pull().reviews, Review(at(101), 2, SECOND, "no_defect", record=False))},
        {
            "starts": (
                Start(at(81), SECOND, "one", ordered=True),
                Start(at(82), SECOND, "two", ordered=True),
                Start(at(81), SECOND, "ci.yml"),
                Start(at(82), SECOND, "ci.yml"),
            )
        },
    ],
)
def test_what_is_done_once_is_not_doubled(changes: dict[str, Any]) -> None:
    assert _compute(_led(_led_pull(**changes)))["items"] == []


def test_a_review_session_of_a_head_that_is_still_open_may_still_run() -> None:
    pull = _led_pull(merged=None, closed=None, review_sessions=(at(82), at(83), at(84)))
    assert _all(_led(pull))["doubled"]["count"] == 0
    assert _all(_led(_led_pull(merged=None, review_sessions=(at(82), at(83), at(84)))))["doubled"]["count"] == 1


UNCOUNTED = Review(at(100), 2, SECOND, "no_defect", counts=False)


@pytest.mark.parametrize(
    ("changes", "missing"),
    [
        ({"reviews": _led_pull().reviews[:2]}, ["review_2"]),
        ({"reviews": _led_pull().reviews[2:]}, ["review_1"]),
        ({"reviews": _led_pull().reviews[:2], "carried": ((2, at(90)),)}, []),
        # what came after the merge neither heals it nor breaks it
        ({"reviews": _led_pull().reviews[:2], "carried": ((2, at(111)),)}, ["review_2"]),
        ({"reviews": (*_led_pull().reviews[:2], Review(at(111), 2, SECOND, "no_defect"))}, ["review_2"]),
        ({"reviews": (*_led_pull().reviews, Review(at(111), 2, SECOND, "defects"))}, []),
        # the head's own review wins over a carried one
        (
            {
                "reviews": (*_led_pull().reviews[:2], Review(at(100), 2, SECOND, "defects")),
                "carried": ((2, at(90)),),
            },
            ["review_2"],
        ),
        ({"reviews": _led_pull().reviews[:2], "visual": ((2, at(90)),)}, []),
        ({"reviews": _led_pull().reviews[:2], "visual": ((2, at(111)),)}, ["review_2"]),
        # a clean one the hub did not count is none and hides what was carried, but for the visual baseline carry; it
        # brings no earlier own one back either, and defects of any model hold. Red before: the first and the last one
        ({"reviews": (*_led_pull().reviews[:2], UNCOUNTED), "carried": ((2, at(90)),)}, ["review_2"]),
        ({"reviews": (*_led_pull().reviews[:2], UNCOUNTED), "visual": ((2, at(90)),)}, []),
        (
            {
                "reviews": (*_led_pull().reviews[:2], replace(UNCOUNTED, result="defects")),
                "visual": ((2, at(90)),),
            },
            ["review_2"],
        ),
        ({"reviews": (*_led_pull().reviews, replace(UNCOUNTED, at=at(105)))}, ["review_2"]),
        ({"checks": (_check(SECOND, 81, 95, "failure"),)}, ["checks"]),
        ({"checks": (_check(SECOND, 81, None, None),)}, ["checks"]),
        ({"checks": (_check(SECOND, 81, 111),)}, ["checks"]),
        ({"checks": (_check(SECOND, 81, 95), _check(SECOND, 112, 120, "failure"))}, []),
        ({"checks": (), "release": True}, []),
    ],
)
def test_a_merge_without_a_review_or_a_check_is_found(changes: dict[str, Any], missing: list[str]) -> None:
    found = _compute(_led(_led_pull(**changes)))
    assert [item["missing"] for item in found["items"] if item["kind"] == "skipped"] == ([missing] if missing else [])
    skipped = found["all"]["figures"]["skipped"]
    if changes.get("release"):
        assert skipped == _none("no_merge")
    else:
        assert skipped["count"] == len(missing)


def _ran(
    name: str, conclusion: str | None = "success", *, workflow: str = "", number: int = 1, source: str = ""
) -> Check:
    ended = None if conclusion is None else at(95)
    return Check(SECOND, name, conclusion, at(81), ended, workflow, number, source=source)


def _status(name: str, conclusion: str = "success", *, number: int = 1) -> Check:
    return replace(_ran(name, conclusion, workflow="commit status", number=number), kind="status")


LOST = Check(SECOND, "lost", None, None, None, "a", 9, unknown=True)
"""A check of the workflow `a` of which the hub does not keep how it stood at the merge."""


def _filed(light: tuple[str, ...], checks: tuple[Check, ...]) -> Task:
    """`_led` with these checks. Each of a workflow among `light` is one of its file, as the hub's mirror names it; the
    aggregate names its source itself."""
    files = set(light) - {figures.AGGREGATE}
    found = (replace(one, source=figures.LIGHT) if one.workflow in files else one for one in checks)
    return _led(_led_pull(light=light, checks=tuple(found)))


@pytest.mark.parametrize(
    ("light", "name"),
    [
        (".github/workflows/pr.yml", ".github/workflows/pr.yml"),
        (figures.AGGREGATE, figures.AGGREGATE),
        (figures.AGGREGATE, f"{APART}{STATUS}"),
    ],
)
def test_the_name_of_a_workflow_stands_for_nothing_else(light: str, name: str) -> None:
    """Anybody may name a workflow like the file of the light one or like a run that stands by itself."""
    passed, failed = _ran("lint", workflow=name, number=2), _ran("lint", "failure", workflow=name)
    found = _compute(_led(_led_pull(light=(light,), checks=(passed,))))["items"]
    assert [item["missing"] for item in found if item["kind"] == "skipped"] == [["checks"]]
    assert _compute(_led(_led_pull(checks=(failed, passed))))["items"] == []  # its newer run replaces the red one


@pytest.mark.parametrize(
    ("light", "checks", "checked"),
    [
        ((), (_ran("ci"),), True),
        ((), (_ran("ci", "skipped"),), False),  # a placeholder that was skipped checked nothing
        ((), (_ran("ci", "neutral"),), False),
        (("static",), (_ran("lint", workflow="static"), _ran("placeholder", "skipped", workflow="static")), True),
        # only a run of the light workflow passes for it: a job or a status of its name never does
        (("static",), (_ran("static", workflow="other"),), False),
        (("static",), (_status("static"),), False),
        ((figures.AGGREGATE,), (_ran(STATUS, workflow="other"), _status(STATUS)), False),
        ((figures.AGGREGATE,), (_ran("lint", workflow=STATUS),), False),  # a workflow may have the aggregate's name
        ((figures.AGGREGATE,), (_ran(STATUS, workflow=figures.AGGREGATE, source=figures.LIGHT),), True),
        # no check run replaces a status and no status a check run, whichever has the higher number
        ((), (_status("ci", "failure"), _ran("ci", number=2)), False),
        ((), (_status("ci", "failure", number=2), _ran("ci")), False),
        ((), (_ran("ci", "failure"), _status("ci", number=2)), False),
        ((), (_status("ci"), _ran("ci", number=2)), True),
        # an entry another one judges decides nothing
        ((), (replace(_status("ci", "failure"), counts=False), _ran("lint")), True),
        ((), (replace(_status("ci"), counts=False),), False),
        (("static",), (_ran("lint", "skipped", workflow="static"), _ran("other", workflow="other")), False),
        (("static", "pr"), (_ran("lint", workflow="static"),), False),
        # a green run of an unknown workflow is of one alone, hides no red one and is no status known by its name
        (("static", "pr"), (_ran("lint"),), False),
        (("static",), (_ran("lint"), _ran("types", "failure")), False),
        (("static",), (_ran("lint", "skipped"),), False),
        ((figures.AGGREGATE,), (_ran("lint"),), False),
        (("static",), (_ran("lint", workflow="static"), _ran("types", None, workflow="static")), False),
        # a newer run of the same name replaces the cancelled one, one of another workflow does not
        ((), (_ran("ci", "cancelled", workflow="a"), _ran("ci", workflow="a", number=2)), True),
        ((), (_ran("ci", "cancelled", workflow="a"), _ran("ci", workflow="b", number=2)), False),
        # whatever the workflow of the other one is, a red run that nothing replaced counts
        ((), (_ran("ci"), _ran("ci", "failure", number=2)), False),
        ((), (_ran("ci"), _ran("ci", "failure", workflow="a", number=2)), False),
        ((), (_ran("ci"), _ran("ci", workflow="a", number=2)), True),  # both are green
        ((), (_ran("ci", "failure", workflow="1", source=figures.SINGLE), _ran("ci", number=2)), False),
        ((), (_ran("ci", "failure"), _ran("ci", workflow="2", number=2, source=figures.SINGLE)), False),
        # the newer green run replaces the one of `x` or is of the missing workflow, never both. Red before: not judged
        (("pr",), (_ran("ci", "failure", workflow="x"), _ran("ci", number=2)), False),
        (("pr",), (_ran("ci", None, workflow="x"), _ran("ci", number=2)), False),
        ((), (_ran("ci", "failure", workflow="x"), _ran("ci", None, workflow="y"), _ran("ci", number=2)), False),
        (("a", "b"), (_ran("ci", "failure", workflow="a"), _ran("ci", number=2)), False),
        # of whichever workflow the newer green run is, the light check passed. Red before: not judged
        (("a",), (_ran("ci", workflow="a"), _ran("ci", number=2)), True),
    ],
)
def test_a_merge_needs_the_light_checks_of_its_repository(
    light: tuple[str, ...], checks: tuple[Check, ...], checked: bool
) -> None:
    items = _compute(_filed(light, checks))["items"]
    assert [item["missing"] for item in items if item["kind"] == "skipped"] == ([] if checked else [["checks"]])


@pytest.mark.parametrize(
    ("light", "checks"),
    [
        # the newer green namesake may be of another workflow, so it hides no red or unfinished run
        ((), (_ran("ci", "failure", workflow="a"), _ran("ci", number=2))),
        ((), (_ran("ci", None, workflow="a"), _ran("ci", number=2))),
        ((), (_ran("ci", "failure"), _ran("ci", workflow="a", number=2))),
        ((), (_ran("ci", "failure"), _ran("ci", number=2))),
        # the light check passed, unless the skipped run replaced it
        (("a",), (_ran("ci", workflow="a"), _ran("ci", "skipped", number=2), _ran("other"))),
        # the green run may be of the light workflow without one. Red on the old state: the merge counted as skipped
        (("a",), (_ran("lint"),)),
        (("a",), (_ran("a"),)),  # its name says nothing of its workflow
        (("a", "b"), (_ran("lint", workflow="a"), _ran("types"))),
        (("a", "b"), (_ran("lint"), _ran("types"))),
        # it replaces the red run of the missing workflow itself, or another run is of the missing one
        (("pr",), (_ran("ci", "failure", workflow="pr"), _ran("ci", number=2))),
        (("pr",), (_ran("ci", "failure", workflow="x"), _ran("ci", number=2), _ran("lint"))),
        (("pr",), (_ran("ci", "failure", workflow="x"), _ran("ci", "skipped", number=2), _ran("ci", number=3))),
    ],
)
def test_a_run_whose_workflow_is_unknown_leaves_the_merge_not_judged(
    light: tuple[str, ...], checks: tuple[Check, ...]
) -> None:
    found = _compute(_filed(light, checks))
    for name in ("skipped", "permitted"):
        assert found["all"]["figures"][name] == _none("not_stored", 1), name
    assert [item for item in found["items"] if item["kind"] in {"skipped", "permitted"}] == []


def _judged(light: tuple[str, ...], checks: tuple[Check, ...]) -> bool | None:
    """Whether the checks of the merge passed (`figures._checked`), None where that is not stored."""
    count = _compute(_filed(light, checks))["all"]["figures"]["skipped"]["count"]
    return None if count is None else count == 0


def _may_be(one: Check) -> list[Check | None]:
    """The check as it may have been: of each workflow, and with `Check.unknown` of each state or not there (None)."""
    of = [
        replace(one, workflow=name) for name in ([one.workflow] if one.workflow else ["a", "b", "x", f"own {one.id}"])
    ]
    if not one.unknown:
        return [*of]
    return [None, *(replace(each, conclusion=stood) for each in of for stood in ("success", "failure", "skipped"))]


def _passes(light: tuple[str, ...], checks: list[Check]) -> bool:
    """The rule for checks whose workflows are all known: the newest run of each name and workflow counts, and a light
    check is the workflow of a green one."""
    newest = {(one.kind, one.name, one.workflow): one for one in sorted(checks, key=lambda one: one.id)}
    stood = {key: one.conclusion for key, one in newest.items() if one.conclusion != "skipped"}
    green = {workflow for (_, _, workflow), conclusion in stood.items() if conclusion == "success"}
    return bool(green) and set(stood.values()) == {"success"} and green.issuperset(light)


def test_runs_of_unknown_workflows_are_judged_over_every_workflow_they_may_be_of() -> None:
    """Invented merges of up to five runs beside the answer of every assignment tried one by one; some have a further
    check of which nobody knows how it stood."""
    drawn = random.Random(5519)
    lights: list[tuple[str, ...]] = [(), ("a",), ("a", "b")]
    answers: set[bool | None] = set()
    for _ in range(3000):
        light = drawn.choice(lights)
        checks = tuple(
            _ran(
                drawn.choice(["ci", "lint", "a"]),  # a job may have the name of a light workflow
                drawn.choice(["success", "success", "failure", "skipped", None]),
                workflow=drawn.choice(["", "", "a", "b", "x"]),
                number=number,
            )
            for number in range(1, drawn.randint(2, 6))
        )
        if drawn.random() < 0.3:
            checks = (*checks, _status("ci", drawn.choice(["success", "failure"]), number=drawn.randint(1, 6)))
        if drawn.random() < 0.2:
            lost = _ran(drawn.choice(["ci", "a"]), None, workflow=drawn.choice(["", "a", "x"]), number=7)
            checks = (*checks, replace(lost, unknown=True))
        found = {
            _passes(light, [one for one in each if one is not None])
            for each in product(*(_may_be(one) for one in checks))
        }
        expected = found.pop() if len(found) == 1 else None
        assert _judged(light, checks) is expected, (light, checks)
        answers.add(expected)
    assert answers == {True, False, None}


@pytest.mark.parametrize(("spare", "checked"), [(0, False), (1, None)])
def test_as_many_runs_as_one_read_takes_are_judged(spare: int, checked: bool | None) -> None:
    red = [_ran("ci", "failure", workflow=f"w{number}", number=number) for number in range(1, 1001)]
    green = [_ran("ci", number=number) for number in range(1001, 2001 + spare)]
    assert _judged(("pr",), (*red, *green)) is checked


@pytest.mark.parametrize(
    ("changes", "kind", "missing"),
    [
        ({"later": True, "reviews": _led_pull().reviews[:2]}, "permitted", ["review_2"]),
        ({"later": True, "reviews": _led_pull().reviews[2:]}, "skipped", ["review_1"]),
        (
            {"later": True, "reviews": (*_led_pull().reviews[:2], Review(at(100), 2, SECOND, "defects"))},
            "skipped",
            ["review_2"],
        ),
        ({"measured": True, "reviews": ()}, "permitted", ["review_1", "review_2"]),
        ({"measured": True, "reviews": (), "checks": ()}, "skipped", ["checks"]),
        # no rule permits a merge over a review that found defects
        ({"measured": True, "reviews": (Review(at(80), 1, SECOND, "defects"),)}, "skipped", ["review_1"]),
        # a clean Review 2 of a model the hub did not count is none
        ({"reviews": (*_led_pull().reviews[:2], UNCOUNTED)}, "skipped", ["review_2"]),
        ({"later": True, "reviews": (*_led_pull().reviews[:2], UNCOUNTED)}, "permitted", ["review_2"]),
        # result rows alone owe no review, but their checks, and a review that found defects holds them too
        ({"rows": True, "reviews": ()}, "permitted", ["review_1", "review_2"]),
        ({"rows": True, "reviews": (), "checks": ()}, "skipped", ["checks"]),
        ({"rows": True, "reviews": (Review(at(80), 1, SECOND, "defects"),)}, "skipped", ["review_1"]),
        # what is unsure of one run hides neither the other one, nor defects, nor missing checks
        ({"unsure": frozenset({2}), "reviews": ()}, "skipped", ["review_1"]),
        (
            {"unsure": frozenset({1}), "reviews": (Review(at(80), 1, SECOND, "defects"),)},
            "skipped",
            ["review_1", "review_2"],
        ),
        ({"unsure": frozenset({2}), "reviews": _led_pull().reviews[:2], "checks": ()}, "skipped", ["checks"]),
        ({"unsure": frozenset({2}), "later": True, "reviews": _led_pull().reviews[:2]}, "permitted", ["review_2"]),
    ],
)
def test_a_merge_the_rules_permit_is_named_apart(changes: dict[str, Any], kind: str, missing: list[str]) -> None:
    found = _compute(_led(_led_pull(**changes)))
    [item] = [item for item in found["items"] if item["what"] == "merge"]
    assert (item["kind"], item["missing"], item["head"]) == (kind, missing, SECOND)
    counts = {name: found["all"]["figures"][name]["count"] for name in ("skipped", "permitted")}
    assert counts == {"skipped": 0, "permitted": 0, kind: 1}


def test_a_review_after_one_that_did_not_count_is_on_purpose() -> None:
    reviews = (*_led_pull().reviews[:2], UNCOUNTED, Review(at(105), 2, SECOND, "no_defect"))
    [item] = _compute(_led(_led_pull(reviews=reviews)))["items"]
    assert (item["kind"], item["what"]) == ("repeated", "review_2")


def test_a_merge_whose_checks_are_not_kept_is_not_judged() -> None:
    """Neither skipped nor permitted can be counted then; a merge that lacked a review as well is skipped anyway."""
    found = _compute(_led(_led_pull(checks=(_ran("ci"), LOST))), _alone())
    for name in ("skipped", "permitted"):
        assert found["mode"]["figures"][name] == _none("not_stored", 1)
        assert found["all"]["figures"][name] == _none("not_stored", 1)
    assert found["no_mode"]["figures"]["skipped"]["count"] == 1
    assert [item["pull"] for item in found["items"] if item["kind"] == "skipped"] == ["invented-org/invented-core#42"]
    found = _compute(_led(_led_pull(checks=(_ran("ci"), LOST), reviews=_led_pull().reviews[:2])))
    assert found["all"]["figures"]["skipped"]["count"] == 1
    assert [item["missing"] for item in found["items"] if item["kind"] == "skipped"] == [["review_2"]]


@pytest.mark.parametrize(
    ("light", "checks", "judged"),
    [
        ((), (LOST, _ran("lint", "failure")), False),
        ((), (LOST, _ran("lint", None)), False),
        ((), (LOST, _status("lost", "failure")), False),  # a check run, so it replaced no status of its name
        ((), (LOST, _ran("lost", "failure", workflow="b")), False),
        (("b",), (LOST, _ran("lint")), None),  # of the light workflow may be the run nobody knows the workflow of
        (("b",), (LOST, _ran("lint", workflow="x")), False),  # the light check is missing, however the lost one stood
        (("a",), (LOST, _ran("lint")), None),  # it may have passed for the light check itself
        ((), (LOST, _ran("lost", "failure", workflow="a")), None),  # it may have replaced the red one
        ((), (LOST,), None),
    ],
)
def test_an_unknown_check_hides_no_other_one_that_failed(
    light: tuple[str, ...], checks: tuple[Check, ...], judged: bool | None
) -> None:
    assert _judged(light, checks) is judged


@pytest.mark.parametrize("mode", [True, False])
def test_a_merge_that_is_not_judged_hides_no_skipped_one_of_its_group(mode: bool) -> None:
    """The counts of the group are not stored then, but `items` names each merge that is known to be skipped."""
    unclear = _led_pull(name="invented-org/invented-core#43", number=43, checks=(_ran("ci"), LOST))
    skipped = _led_pull(checks=(LOST, _ran("lint", "failure")))
    found = _compute(Task("task-led", mode=mode, pulls=(unclear, skipped)))
    for view in (found["all"], found["mode" if mode else "no_mode"], found["tasks"][0]):
        assert view["figures"]["skipped"] == view["figures"]["permitted"] == _none("not_stored", 1)
    named = [(item["pull"], item["missing"]) for item in found["items"] if item["kind"] == "skipped"]
    assert named == [("invented-org/invented-core#41", ["checks"])]


def test_a_merge_whose_missing_review_may_have_been_covered_is_not_judged() -> None:
    unsure: dict[str, Any] = {"unsure": frozenset({2})}
    found = _compute(_led(_led_pull(**unsure, reviews=_led_pull().reviews[:2])))
    for name in ("skipped", "permitted"):
        assert found["all"]["figures"][name] == _none("not_stored", 1), name
    assert _compute(_led(_led_pull(**unsure)))["all"]["figures"]["skipped"]["count"] == 0  # the head has its own review


def test_what_a_second_task_is_unsure_of_holds_for_the_shared_pull_request() -> None:
    reviews = _led_pull().reviews[:2]
    second = Task("task-second", mode=True, pulls=(_led_pull(unsure=frozenset({2}), reviews=reviews),))
    assert _in_every_view(_compute(_led(_led_pull(reviews=reviews)), second), "skipped") == _none("not_stored", 1)


def test_waits_the_hub_did_not_keep_yet_are_not_measured() -> None:
    found = _compute(_led(waits=((2, 30),)), _alone())
    assert found["all"]["figures"]["github_waits"] == _some(2, max=30)
    found = _compute(_led(waits=((2, 30),), waits_kept=False), _alone())
    assert found["all"]["figures"]["github_waits"] == _none("not_stored")
    assert found["no_mode"]["figures"]["github_waits"] == _some(0)


def test_a_head_that_only_takes_the_base_in_is_no_fix() -> None:
    assert _all(_led(_led_pull(same=frozenset({SECOND}))))["fix_merge"] == _one(6000)


def test_a_review_that_began_before_the_head_arrived_is_left_out() -> None:
    early = _led_pull(reviews=(Review(at(40), 1, FIRST, "no_defect", started=at(5)),))
    assert _all(_led(early))["review_start"] == _none("not_stored", 1)


def test_a_merged_pull_request_without_a_review_has_no_publishing() -> None:
    shown = _all(_led(_led_pull(reviews=())))
    assert (shown["review_start"], shown["merge"]) == (_none("no_review"), _none("no_review"))
    unknown_head = _led_pull(reviews=(Review(at(40), 1, "c" * 40, "no_defect"),))
    assert _all(_led(unknown_head))["merge"] == _none("no_review")


def test_only_what_happened_until_the_end_of_the_period_counts() -> None:
    shown = _all(_led(), until=at(70))
    assert shown["review_start"] == _one(120)
    assert (shown["merge"], shown["fix_merge"]) == (_none("no_merge"), _none("no_merge"))
    assert shown["jobs_at_once"] == _some(3, max=1)
    assert _compute(_led(), until=at(-1))["all"]["pulls"] == 0


def test_a_head_replaced_after_the_period_is_still_the_first_one() -> None:
    """The head the review names is known only by the change that replaced it, which came after the end."""
    pull = _led_pull(merged=None, closed=None, changes=(Change(at(60), "head", FIRST, SECOND),))
    shown = _all(_led(pull, STEPS[:3]), until=at(50))
    assert shown["review_start"] == _one(720)  # from its creation to the start of the review
    assert shown["merge"] == _none("no_merge")


def test_what_happens_exactly_at_the_end_of_the_period_does_not_count() -> None:
    merged = _all(_led(), until=at(110))
    assert (merged["merge"], merged["fix_merge"], merged["skipped"]) == (_none("no_merge"),) * 3
    assert _all(_led(), until=at(110.1))["merge"] == _one(6000)
    assert _all(_led(), until=at(40))["review_start"] == _none("no_review")
    assert _all(_led(), until=at(40.1))["review_start"] == _one(120)
    assert _all(_led(), until=at(60))["jobs_at_once"] == _some(2, max=1)
    assert _compute(_led(), until=at(0))["all"]["pulls"] == 0
    # the two hours of the job of minute 60 end with the period, and what followed then is no part of it
    open_pull = _led_pull(merged=None, closed=None, changes=_led_pull().changes[:2])
    assert _all(_led(open_pull, STEPS[:4]), until=at(180))["lost"]["count"] == 0
    assert _all(_led(open_pull, STEPS[:4]), until=at(180.1))["lost"]["count"] == 1


def _of_two_repositories(head: str | None, *, outside: bool = False, heads: tuple[str, ...] = ()) -> dict[str, Any]:
    """The figures of a job for number 41, which a pull request of each of two repositories has, one of them with
    `outside` from before the period, which had the `heads`; the other task has no mode."""
    known: dict[str, Any] = {"merged": None, "closed": None, "changes": (), "reviews": (), "checks": ()}
    core = _led_pull(**known, created=at(5))
    other = _led_pull(**known, name="invented-org/invented-app#41", head=FIRST)
    older = Outside(41, at(-60), other.name, frozenset(heads))
    steps = (Step(at(6), "review_1", "review_1", head, number=41),)
    task = Task("two", mode=True, pulls=(core,) if outside else (other, core), steps=steps)
    return _compute(replace(task, outside=(older,)) if outside else task, _alone())


@pytest.mark.parametrize(("head", "name"), [(FIRST, "invented-app"), (SECOND, "invented-core")])
def test_a_job_for_a_number_of_two_repositories_belongs_to_the_one_with_its_head(head: str, name: str) -> None:
    found = _of_two_repositories(head)
    assert [item["pull"] for item in found["items"] if item["kind"] == "lost"] == [f"invented-org/{name}#41"]
    assert found["mode"]["figures"]["jobs_at_once"] == _some(1, max=1)


@pytest.mark.parametrize("head", [None, "c" * 40])
def test_a_job_that_may_mean_two_pull_requests_leaves_its_figures_not_measured(head: str | None) -> None:
    found = _of_two_repositories(head)
    for name in figures.OF_STEPS:
        assert found["mode"]["figures"][name] == found["all"]["figures"][name] == _none("not_stored", 2), name
    assert {item["task"] for item in found["items"]} == {"task-alone"}
    assert found["mode"]["figures"]["merge"] == _none("no_merge")  # it needs no row of the coordinator
    assert found["no_mode"]["figures"]["waits"]["count"] == 2
    assert found["no_mode"]["figures"]["lost"] == _none("no_mode")


def test_a_job_for_an_unknown_head_of_a_number_belongs_to_the_pull_request_before_the_period() -> None:
    """Every head of a pull request of the period is known, so the head is of the older one, which counts nowhere."""
    assert _of_two_repositories("c" * 40, outside=True)["mode"]["figures"]["jobs_at_once"] == _some(0, max=0)
    assert _of_two_repositories(SECOND, outside=True)["mode"]["figures"]["jobs_at_once"] == _some(1, max=1)
    assert _of_two_repositories(None, outside=True)["mode"]["figures"]["lost"] == _none("not_stored", 1)


def test_a_job_for_a_head_an_older_pull_request_of_the_number_had_too_is_not_judged() -> None:
    """Nothing tells which of the two the row means; a head only one of them had still does."""
    shared = _of_two_repositories(SECOND, outside=True, heads=(FIRST, SECOND))
    for name in figures.OF_STEPS:
        assert shared["mode"]["figures"][name] == _none("not_stored", 1), name
    assert {item["task"] for item in shared["items"]} == {"task-alone"}
    for head, jobs in ((FIRST, 0), (SECOND, 1)):
        told = _of_two_repositories(head, outside=True, heads=(FIRST,))
        assert told["mode"]["figures"]["jobs_at_once"]["count"] == jobs, head


def test_a_lost_job_is_found_and_a_followed_or_replaced_one_is_not() -> None:
    open_pull = _led_pull(merged=None, closed=None, changes=_led_pull().changes[:2])
    lost = _compute(_led(open_pull, STEPS[:4]))
    assert lost["all"]["figures"]["lost"]["count"] == 1
    item = next(item for item in lost["items"] if item["kind"] == "lost")
    assert (item["what"], item["head"], item["at"]) == ("job_review_1", SECOND, "2026-12-01T09:00:00.000Z")
    delivered = (*STEPS[:4], Step(at(61), "review_1", delivery=True))
    assert _all(_led(open_pull, delivered))["lost"]["count"] == 0
    assert _all(_led(open_pull, STEPS[:1]))["lost"]["count"] == 0  # its head was replaced within the time
    assert _all(_led(open_pull, STEPS[:4]), until=at(100))["lost"]["count"] == 0  # the time is not over
    for reason in ("undelivered", "session_ended"):  # the hub told it again or started a session: nobody took it yet
        repeated = Step(at(75), "review_1", "review_1", SECOND, reason=reason)
        assert _all(_led(open_pull, (*STEPS[:4], repeated)))["lost"]["count"] == 1, reason
        taken = Step(at(80), "review_1", delivery=True)
        assert _all(_led(open_pull, (*STEPS[:4], repeated, taken)))["lost"]["count"] == 0, reason
    # a reason follows a job only after its delivery: before it nobody took the job, whatever the hub names
    for reason in ("review_late", "review_running"):
        named = Step(at(75), "review_1", reason=reason)
        assert _all(_led(open_pull, (*STEPS[:4], named)))["lost"]["count"] == 1, reason
        assert _all(_led(open_pull, (*delivered, named)))["lost"]["count"] == 0, reason


def test_jobs_of_two_pull_requests_run_at_the_same_time() -> None:
    """A row without a number means the pull request with the highest number then; one names the number of the other.
    The row that names an older pull request from before the period counts for none."""
    other = _led_pull(name="invented-org/invented-core#43", number=43, created=at(5), changes=(), head=FIRST)
    steps = (
        Step(at(1), "review_1", "review_1", EMPTY, number=7),
        Step(at(6), "review_1", "review_1", FIRST),
        Step(at(10), "review_1", "review_1", FIRST, number=41),
        Step(at(20), "checks", number=41),
        Step(at(30), "checks", "rerun"),
    )
    task = Task("two", mode=True, pulls=(_led_pull(), other), outside=(Outside(7, at(-60)),), steps=steps)
    assert _all(task)["jobs_at_once"] == _some(3, max=2)
    lone = Task("none", mode=True, pulls=(_led_pull(),), steps=(Step(at(1), "start", number=99),))
    assert _all(lone)["jobs_at_once"] == _some(0, max=0)


def test_a_row_without_number_and_head_means_the_highest_number_as_the_driver_does() -> None:
    """Also when that pull request is not the newest one; before it existed the row means the one that did."""
    known: dict[str, Any] = {"merged": None, "closed": None, "changes": (), "reviews": (), "checks": ()}
    low = _led_pull(**known, created=at(5))
    high = _led_pull(**known, name="invented-org/invented-core#43", number=43, created=at(0))
    for lows, highs, meant in ((low, high, 43), (low, replace(high, created=at(8)), 41)):
        steps = (Step(at(6), "review_1", "review_1"),)
        items = _compute(Task("two", mode=True, pulls=(highs, lows), steps=steps))["items"]
        lost = [item["pull"] for item in items if item["kind"] == "lost"]
        assert lost == [f"invented-org/invented-core#{meant}"]


@pytest.mark.parametrize(
    ("created", "follows", "lost"),
    [
        # the task handed number 50 over and goes on with 41, whose rows name no number from then on
        (1, Step(at(12), "review_1", delivery=True), []),
        # 50 came after the job was ordered
        (11, Step(at(12), "review_1", delivery=True), []),
        # a row that is no delivery is of the highest number: 50 was closed, or the task took it over just now
        (1, Step(at(12), machine.CLOSED), [41]),
        (1, Step(at(12), "checks"), [41]),
        (11, Step(at(12), "checks"), [41]),
    ],
)
def test_a_delivery_without_a_number_belongs_to_the_job_before_and_no_other_row_does(
    created: int, follows: Step, lost: list[int]
) -> None:
    known: dict[str, Any] = {"merged": None, "closed": None, "changes": (), "reviews": (), "checks": ()}
    low = _led_pull(**known)
    high = _led_pull(**known, name="invented-org/invented-core#50", number=50, created=at(created), head=FIRST)
    before = (Step(at(5), "review_1", "review_1", FIRST), Step(at(6), "review_1", delivery=True))
    steps = (*(before if created < 5 else ()), Step(at(10), "review_1", "review_1", SECOND), follows)
    items = _compute(Task("old", mode=True, pulls=(low, high), steps=steps))["items"]
    found = [item["pull"] for item in items if item["kind"] == "lost"]
    assert found == [f"invented-org/invented-core#{number}" for number in lost]
    assert not [item for item in items if item["kind"] == "doubled"]


THIRD = "c" * 40
"""The head of number 50 in the test below."""


@pytest.mark.parametrize(
    ("before", "after", "lost"),
    [
        # the task handed 50 over, without a job or with one a session had got, so the delivery names no number
        ((), (), []),
        ((Step(at(5), "review_1", "review_1", THIRD), Step(at(6), "review_1", delivery=True)), (), []),
        # with a job nobody had got: the step of the delivery, or the end of 50, tells that it is of 41
        ((Step(at(5), "checks", "rerun", THIRD),), (), [50]),
        ((Step(at(5), "review_1", "review_1", THIRD), Step(at(11), machine.CLOSED)), (), []),
        # both jobs reach the session in one prompt: the row without a number is of 50, the newest one
        ((Step(at(5), "review_1", "review_1", THIRD),), (Step(at(12), "review_1", delivery=True, number=41),), []),
    ],
    ids=["no job", "a delivered one", "one of another step", "one that ended", "one in the same prompt"],
)
def test_a_delivery_without_a_number_may_be_of_a_job_ordered_with_one(
    before: tuple[Step, ...], after: tuple[Step, ...], lost: list[int]
) -> None:
    """Number 41 gets its job while 50 is the newest one, and the same job again 18 minutes after the delivery. Red
    before: the delivery counted for 50, so the second job was doubled and not repeated."""
    known: dict[str, Any] = {"merged": None, "closed": None, "changes": (), "reviews": (), "checks": ()}
    low = _led_pull(**known)
    high = _led_pull(**known, name="invented-org/invented-core#50", number=50, created=at(1), head=THIRD)
    steps = (
        *before,
        Step(at(10), "review_1", "review_1", SECOND, number=41),
        Step(at(12), "review_1", delivery=True),
        *after,
        Step(at(30), "review_1", "review_1", SECOND, number=41),
        Step(at(31), "review_1", delivery=True, number=41),
    )
    items = _compute(Task("old", mode=True, pulls=(low, high), steps=steps))["items"]
    found = {
        kind: [item["pull"] for item in items if item["kind"] == kind and str(item["what"]).startswith("job_")]
        for kind in ("repeated", "doubled", "lost")
    }
    name = "invented-org/invented-core#{}".format
    assert found == {"repeated": [name(41)], "doubled": [], "lost": [name(number) for number in lost]}


def test_a_shared_pull_request_counts_once_in_a_group() -> None:
    shared = Task("other", mode=False, pulls=(_led_pull(),))
    found = _compute(shared, _led())
    assert (found["all"]["pulls"], found["mode"]["pulls"], found["no_mode"]["pulls"]) == (1, 1, 1)
    assert found["all"]["figures"]["waits"]["count"] == 0  # the one of the task with the mode


OPEN: dict[str, Any] = {"merged": None, "closed": None, "changes": _led_pull().changes[:2]}


def _sharing(steps: tuple[Step, ...], first: tuple[Step, ...] = STEPS, **changes: Any) -> dict[str, Any]:
    """The figures of two tasks with the mode that share a pull request: the second one with `steps`."""
    pull = _led_pull(**changes)
    return _compute(_led(pull, first), Task("task-second", mode=True, pulls=(pull,), steps=steps))


def _in_every_view(found: dict[str, Any], name: str) -> Any:
    """The figure, which is the same in both groups and for both tasks."""
    views = [found["mode"], found["all"], *found["tasks"]]
    assert [view["figures"][name] for view in views] == [views[0]["figures"][name]] * 4
    return views[0]["figures"][name]


def test_a_lost_job_of_a_second_task_with_the_pull_request_is_found() -> None:
    """Also while the first task goes on: its rows follow no job of the second one."""
    found = _sharing((Step(at(62), "review_1", "review_1", SECOND),), **OPEN)
    assert _in_every_view(found, "lost") == _some(1)
    [lost] = [item for item in found["items"] if item["kind"] == "lost"]
    assert (lost["task"], lost["what"], lost["head"]) == ("task-second", "job_review_1", SECOND)
    assert (lost["at"], lost["pull"]) == ("2026-12-01T09:02:00.000Z", "invented-org/invented-core#41")


def test_a_doubled_job_of_a_second_task_with_the_pull_request_is_found() -> None:
    """A step of the first task between the two does not make the second one a job on purpose."""
    twice = (Step(at(61), "fixing", "fix_checks", SECOND), Step(at(90), "fixing", "fix_checks", SECOND))
    found = _sharing(twice)
    assert _in_every_view(found, "doubled") == _some(1)
    assert _in_every_view(found, "repeated") == _some(0)
    [item] = [item for item in found["items"] if item["kind"] == "doubled"]
    assert (item["task"], item["what"], item["count"]) == ("task-second", "job_fix_checks", 2)


def test_the_same_job_ordered_by_two_tasks_is_doubled() -> None:
    found = _sharing((Step(at(65), "review_1", "review_1", SECOND),))
    assert _in_every_view(found, "doubled") == _some(1)
    assert _in_every_view(found, "jobs_at_once") == _some(5, max=2)
    [item] = [item for item in found["items"] if item["kind"] == "doubled"]
    assert (item["task"], item["what"], item["head"]) == ("task-second", "job_review_1", SECOND)


TAKEN = (Step(at(70), "review_1", "review_1", SECOND), Step(at(71), "review_1", delivery=True))
"""The job of minute 60 nobody had taken, ordered by the task that took the pull request over."""


def _without_facts(minutes: float) -> tuple[Step, ...]:
    """The rows of a task whose pull request another task drives: the coordinator has none for it any more."""
    return Step(at(minutes), machine.START), Step(at(minutes), machine.START, reason="not_tied")


@pytest.mark.parametrize(
    ("earlier", "later"),
    [
        ((), ()),
        ((), (Step(at(95), machine.CLOSED),)),
        # the first task stays open, and the second one had the mode before it took the pull request over
        ((), _without_facts(70.2)),
        (_without_facts(5), ()),
        (_without_facts(5), (*_without_facts(70.2), Step(at(95), machine.CLOSED))),
    ],
)
def test_a_hand_over_to_another_task_is_neither_a_doubled_nor_a_lost_step(
    earlier: tuple[Step, ...], later: tuple[Step, ...]
) -> None:
    """Rows that do not say that their task led the pull request tell nothing: those of the second task from `earlier`,
    and those the first one still writes `later`."""
    found = _sharing((*earlier, *TAKEN), (*STEPS[:4], *later), **OPEN)
    counts = {name: _in_every_view(found, name)["count"] for name in ("doubled", "repeated", "lost")}
    assert counts == {"doubled": 0, "repeated": 1, "lost": 0}
    assert _in_every_view(found, "jobs_at_once") == _some(4, max=1)
    [item] = [item for item in found["items"] if item["kind"] == "repeated"]
    assert (item["task"], item["what"], item["head"]) == ("task-second", "job_review_1", SECOND)


@pytest.mark.parametrize(
    ("first", "second", "counts", "task"),
    [
        # nothing followed the job of the task that took the pull request over
        (STEPS[:4], TAKEN[:1], (0, 1, 1), "task-second"),
        # it took it over only after the two hours of the first task's job
        (STEPS[:4], (Step(at(181), "checks"),), (0, 0, 1), "task-led"),
        # it ordered the job twice itself
        (STEPS[:4], (TAKEN[0], Step(at(70.5), "review_1", "review_1", SECOND), TAKEN[1]), (1, 1, 0), "task-second"),
        # the review was there and clean since minute 80, so nothing was left to order
        (
            STEPS[:4],
            (Step(at(90), "review_1", "review_1", SECOND), Step(at(91), "review_1", delivery=True)),
            (1, 0, 0),
            "task-second",
        ),
        # the first task goes on, so both led it: no hand-over
        ((*STEPS[:4], Step(at(72), "review_1", delivery=True)), TAKEN, (1, 0, 0), "task-second"),
    ],
)
def test_a_real_doubled_or_lost_step_is_found_after_a_hand_over_too(
    first: tuple[Step, ...], second: tuple[Step, ...], counts: tuple[int, int, int], task: str
) -> None:
    found = _sharing(second, first, **OPEN)
    assert tuple(_in_every_view(found, name)["count"] for name in ("doubled", "repeated", "lost")) == counts
    assert {item["task"] for item in found["items"] if item["kind"] in {"doubled", "lost"}} == {task}


@pytest.mark.parametrize(
    ("later", "kind"),
    [
        # the clean one of minute 80 counted no more. Red on the old state: the order counted as doubled
        ((Review(at(85), 1, SECOND, "defects"),), "repeated"),
        ((Review(at(85), 1, SECOND, "defects"), Review(at(86), 1, SECOND, "no_defect", record=False)), "repeated"),
        ((Review(at(85), 1, SECOND, "defects"), Review(at(88), 1, SECOND, "no_defect")), "doubled"),
        ((Review(at(95), 1, SECOND, "defects"),), "doubled"),  # it came after the order
    ],
    ids=["superseded", "the comment of an older one", "clean again", "superseded later"],
)
def test_the_newest_review_decides_whether_an_order_after_a_hand_over_is_doubled(
    later: tuple[Review, ...], kind: str
) -> None:
    second = (Step(at(90), "review_1", "review_1", SECOND), Step(at(91), "review_1", delivery=True))
    found = _sharing(second, STEPS[:4], **OPEN, reviews=(*_led_pull().reviews[:2], *later))
    [item] = [item for item in found["items"] if item["what"] == "job_review_1"]
    assert (item["kind"], item["task"], item["head"]) == (kind, "task-second", SECOND)


FIXES = (
    Step(at(61), "fixing", "fix_checks", SECOND, cause="light"),
    Step(at(62), "fixing", delivery=True),
    Step(at(64), "fixing", "fix_checks", SECOND, cause="light_findings"),
)


@pytest.mark.parametrize(
    ("first", "second", "doubled", "repeated"),
    [
        # a session got the job of minute 60 at minute 61: the 15 minutes hold as within one task
        ((GIVEN,), (AGAIN,), 0, 1),
        ((GIVEN,), (Step(at(75), "review_1", "review_1", SECOND),), 1, 0),
        ((Step(at(68), "review_1", delivery=True),), TAKEN, 1, 0),
        # the session the hub starts for the new task is not the one that had the job
        (
            (GIVEN,),
            (
                Step(at(65), "review_1", "review_1", SECOND),
                Step(at(66), "review_1", "review_1", SECOND, reason=figures.SESSION_ENDED),
            ),
            1,
            0,
        ),
        # the last order of the first task counts, which was on purpose itself
        (
            (GIVEN, AGAIN, Step(at(77), "review_1", delivery=True)),
            (Step(at(78), "review_1", "review_1", SECOND),),
            1,
            1,
        ),
        (FIXES[:2], FIXES[2:], 0, 1),  # for another cause
    ],
)
def test_a_job_a_session_had_got_is_no_double_after_a_hand_over_only_as_within_one_task(
    first: tuple[Step, ...], second: tuple[Step, ...], doubled: int, repeated: int
) -> None:
    found = _sharing(second, (*STEPS[:4], *first), **OPEN)
    assert _in_every_view(found, "doubled") == _some(doubled)
    assert _in_every_view(found, "repeated") == _some(repeated)


@pytest.mark.parametrize(
    "first",
    [
        STEPS[:4],  # both tasks ordered it at the same moment
        (
            Step(at(59), "review_1", "review_1", SECOND),
            Step(at(60), "review_1", "review_1", SECOND, reason="undelivered"),
        ),
    ],
)
def test_a_doubled_job_names_the_task_that_ordered_it_also_at_the_same_moment(first: tuple[Step, ...]) -> None:
    """A row of the first task with the same time and job, an order or only a reason, does not take its place."""
    found = _sharing((STEPS[3],), first, **OPEN)
    [item] = [item for item in found["items"] if item["kind"] in {"doubled", "repeated"}]
    assert (item["kind"], item["task"], item["what"]) == ("doubled", "task-second", "job_review_1")
    assert item["at"] == "2026-12-01T09:00:00.000Z"


class _Counted(Step):
    """A row that counts how often something of it is read: the work of a computation, whatever a clock says."""

    reads: ClassVar[int] = 0

    def __getattribute__(self, name: str) -> Any:
        _Counted.reads += 1
        return super().__getattribute__(name)


def _reads(tasks: int, heads: int) -> int:
    """How often the rows are read for a pull request that went through so many tasks, each of which ordered the same
    review of so many heads."""
    shared = []
    for place in range(tasks):
        begin = 1000 * place
        rows = [
            row
            for minute in range(heads)
            for row in (
                _Counted(at(begin + minute), "review_1", "review_1", f"{minute:040x}"),
                _Counted(at(begin + minute + 0.5), "review_1", delivery=True),
            )
        ]
        shared.append(Task(f"task-{place}", mode=True, pulls=(_led_pull(**OPEN),), steps=tuple(rows)))
    _Counted.reads = 0
    found = _compute(*shared, until=at(1000 * tasks))
    assert found["all"]["figures"]["repeated"]["count"] == heads
    return _Counted.reads


@pytest.mark.parametrize(("tasks", "heads"), [(2, 200), (4, 100)])
def test_twice_the_rows_are_twice_the_work(tasks: int, heads: int) -> None:
    """Neither more jobs of a task nor more tasks with the pull request make each row cost more."""
    assert _reads(tasks, heads) < 2.5 * _reads(2, 100)


def test_a_row_of_a_second_task_that_may_mean_two_pull_requests_leaves_the_group_not_measured() -> None:
    other = _led_pull(name="invented-org/invented-app#41", head=FIRST, changes=())
    unclear = Task("task-second", mode=True, pulls=(_led_pull(), other), steps=(Step(at(6), "checks", number=41),))
    found = _compute(_led(), unclear)
    for name in figures.OF_STEPS:
        assert found["mode"]["figures"][name] == found["all"]["figures"][name] == _none("not_stored", 2), name
        assert found["tasks"][0]["figures"][name] == _none("not_stored", 1), name


@pytest.mark.parametrize(
    ("mark", "name", "why"),
    [({"cut": True}, "merge", "cut"), ({"checks": (_ran("ci"), LOST)}, "skipped", "not_stored")],
)
def test_a_mark_of_a_second_task_holds_for_the_shared_pull_request(mark: dict[str, Any], name: str, why: str) -> None:
    second = Task("task-second", mode=True, pulls=(_led_pull(**mark),))
    assert _in_every_view(_compute(_led(), second), name) == _none(why, 1)


def test_a_cut_pull_request_is_left_out() -> None:
    found = _compute(_led(_led_pull(cut=True)))
    assert found["all"]["figures"]["merge"] == _none("cut", 1)
    assert found["all"]["pulls"] == 1
    assert found["tasks"][0]["cut"] == ["pulls"]


def _cut(found: dict[str, Any]) -> set[str]:
    return {name for name, figure in found["figures"].items() if figure["not_measured"] == "cut"}


@pytest.mark.parametrize("read", sorted(set(figures.TOO_SMALL) - {"pull"}))
def test_a_figure_a_cut_read_may_make_too_small_is_not_measured(read: str) -> None:
    found = _compute(_led(cut=(read,)), _alone())
    assert _cut(found["all"]) == _cut(found["mode"]) == _cut(found["tasks"][0]) == set(figures.TOO_SMALL[read])
    assert _cut(found["no_mode"]) == _cut(found["tasks"][1]) == set()  # the other task was read whole
    assert all(found["all"]["figures"][name]["count"] is None for name in figures.TOO_SMALL[read])


def test_one_cut_pull_request_makes_every_figure_of_its_group_unmeasured() -> None:
    other = _led_pull(name="invented-org/invented-core#43", number=43, cut=True)
    found = _compute(Task("two", mode=True, pulls=(_led_pull(), other), steps=STEPS), _alone(cut=True))
    assert _cut(found["all"]) == _cut(found["mode"]) == set(figures.OF_PULLS)
    assert found["mode"]["figures"]["doubled"] == _none("cut", 1)
    # without the mode its figures are never measurable, cut or not
    assert found["no_mode"]["figures"]["lost"] == _none("no_mode")
    assert _cut(found["no_mode"]) == set(figures.OF_PULLS) - {"lost", "jobs_at_once"}


def test_each_pull_request_is_computed_once_for_every_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its task, all tasks and the group of the mode show the same finding, which is computed once."""
    calls: dict[str, int] = {}
    for name in ("_of_task", "_waits", "_repeats", "_lacks", "_lost"):
        known = getattr(figures, name)

        def counted(*args: Any, name: str = name, known: Any = known) -> Any:
            calls[name] = calls.get(name, 0) + 1
            return known(*args)

        monkeypatch.setattr(figures, name, counted)
    _compute(_led(), _alone())
    assert calls == {"_of_task": 2, "_waits": 2, "_repeats": 2, "_lacks": 2, "_lost": 1}


def test_prompts_are_counted_per_pull_request() -> None:
    mid = Step(at(12), "review_1", delivery=True, mid=True)
    other = _led_pull(name="invented-org/invented-core#43", number=43, created=at(5))
    task = Task("two", mode=True, pulls=(_led_pull(), other), steps=(mid,), turns=4)
    assert _all(task)["prompts"] == {**_one(2.5), "count": 5}


def test_the_findings_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figures, "ITEMS_SHOWN", 1)
    found = _compute(_alone())
    assert ([item["kind"] for item in found["items"]], found["items_left_out"]) == (["skipped"], 2)


def test_the_hubs_load() -> None:
    assert figures.not_stored() == _none("not_stored")
    assert figures.withheld() == _none("withheld")
    assert figures.hub_waits(3, 70) == _some(3, max=70)
