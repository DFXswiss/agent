"""U-HUB-coordinator: the figures of the pull request process as a pure function over stored rows
(`agent_hub.coordinator.figures`): small invented histories with known figures, with and without the mode. Times are
minutes after `START`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.coordinator import figures
from agent_hub.coordinator.figures import Change, Check, Outside, Pull, Review, Start, Step, Task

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
            "skipped": _some(0),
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
    found = _compute(Task("idle", mode=True, outside=(Outside(7, at(-900)),), turns=2, cut=("sessions",)))
    shown = found["all"]["figures"]
    names = ("review_start", "merge", "fix_merge", "waits", "doubled", "skipped", "lost")
    assert {name: shown[name] for name in names} == dict.fromkeys(names, _none("no_pull"))
    assert shown["prompts"] == _none("no_pull", 1)
    assert (found["tasks"][0]["outside"], found["tasks"][0]["cut"]) == (1, ["sessions"])


def test_an_unnamed_wait_is_found_and_a_named_one_is_not() -> None:
    """The coordinator names nothing, then only that it knows no reason; its reason and its job name a wait."""
    unnamed = (*STEPS[:3], Step(at(60), "review_1"), *STEPS[4:])
    assert _all(_led(steps=unnamed))["waits"] == _one(18 * 60)  # from the start of the review at 62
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


@pytest.mark.parametrize(
    ("changes", "missing"),
    [
        ({"reviews": _led_pull().reviews[:2]}, ["review_2"]),
        ({"reviews": _led_pull().reviews[2:]}, ["review_1"]),
        ({"reviews": _led_pull().reviews[:2], "carried": frozenset({2})}, []),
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
    late = Step(at(75), "review_1", reason="review_late")
    assert _all(_led(open_pull, (*STEPS[:4], late)))["lost"]["count"] == 1


def test_jobs_of_two_pull_requests_run_at_the_same_time() -> None:
    """A row without a number means the newest pull request then; one names the number of the other. The row that names
    an older pull request from before the period counts for none."""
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


def test_a_shared_pull_request_counts_once_in_a_group() -> None:
    shared = Task("other", mode=False, pulls=(_led_pull(),))
    found = _compute(shared, _led())
    assert (found["all"]["pulls"], found["mode"]["pulls"], found["no_mode"]["pulls"]) == (1, 1, 1)
    assert found["all"]["figures"]["waits"]["count"] == 0  # the one of the task with the mode


def test_a_cut_pull_request_is_left_out() -> None:
    found = _compute(_led(_led_pull(cut=True)))
    assert found["all"]["figures"]["merge"] == _none("cut", 1)
    assert found["all"]["pulls"] == 1
    assert found["tasks"][0]["cut"] == ["pulls"]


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
    assert figures.hub_waits(3, 70) == _some(3, max=70)
