"""U-HUB-subscriptions (the course of the summary read in pages, ADR-2469, ADR-2721 point 10;
`agent_hub.subscriptions.coursepages`): `GET /v1/me/subscriptions/summary` with a span reads the prepared rows of at
most `PAGE` subscriptions per statement and answers the course of all of them. Whatever the size of a page, the course
is the one function computed from every sample (`_reference` of `test_subscription_step_course.py`), and every
subscription is read in exactly one page."""

from __future__ import annotations

import functools
import operator
import random
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.analysis.reads import MAX_DAYS
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import coursepages, history, stepcourse, summary
from tests.platform.hub.models.steps_support import filled
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_step_course import _reference, _Scene, _window
from tests.platform.hub.orgs.support import new_id

SUMMARY = "/v1/me/subscriptions/summary"


@pytest.fixture
def scene(keys: Keys) -> _Scene:
    """Every kind of row with its samples (`_Scene`), the backfill done."""
    found = _Scene(keys, 7)
    found.first()
    filled(keys.hub)
    return found


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The keys of the rows of every page the hub reads, in their order."""
    found: list[list[str]] = []
    read = stepcourse.read

    def spy(connection: Any, user: UUID, rows: Any, *args: Any, **kwargs: Any) -> stepcourse.Read:
        found.append([row.key for row in rows])
        return read(connection, user, rows, *args, **kwargs)

    monkeypatch.setattr(stepcourse, "read", spy)
    return found


def _params(scene: _Scene, seconds: int = 86_400, step: int = 300) -> dict[str, str]:
    return {"names": scene.query["names"], **_window(scene.keys.hub.clock(), seconds, step)}


def _get(actor: Any, params: dict[str, str]) -> dict[str, Any]:
    answer = actor.browser.get(SUMMARY, params=params)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def _countable(scene: _Scene) -> list[str]:
    keys, now = scene.keys, scene.keys.hub.clock()
    query = summary.checked(_params(scene), now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = summary.read(connection, UUID(scene.writer.id), summary.Query(query.names, None), platform, now).rows
    return [row.key for row in rows if not summary.unverifiable(row)]


def _course(answer: dict[str, Any]) -> dict[bool, Any]:
    return {False: answer["general"]["history"], True: answer["fable"]["history"]}


def _whole(total: int, *, prepared: bool = True) -> dict[str, Any]:
    """`history_page` of a course of `total` subscriptions."""
    return {"next": None, "counted": total, "total": total, "restarted": False, "prepared": prepared}


@pytest.mark.parametrize("size", [1, 2, 5, 1000])
def test_the_course_is_the_one_of_every_subscription_whatever_the_size_of_a_page(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    monkeypatch.setattr(coursepages, "PAGE", size)
    countable = _countable(scene)
    assert len(countable) > 5
    for seconds, step in ((86_400, 300), (604_800, 1800), (7_776_000, 21_600)):
        params = _params(scene, seconds, step)
        pages.clear()
        answer = _get(scene.writer, params)
        assert answer["history_page"] == _whole(len(countable))
        assert _course(answer) == _reference(keys, scene.writer.id, params), (size, step)
        # every subscription in exactly one page, in the order of the rows
        assert [key for found in pages for key in found] == countable
        assert [len(found) for found in pages[:-1]] == [size] * (-(-len(countable) // size) - 1)


def test_the_page_boundaries(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page as large as the rows, one less and one more: one or two pages, each subscription once."""
    countable = _countable(scene)
    total = len(countable)
    params = _params(scene)
    for size, expected in ((total, 1), (total - 1, 2), (total + 1, 1)):
        monkeypatch.setattr(coursepages, "PAGE", size)
        pages.clear()
        answer = _get(scene.writer, params)
        assert len(pages) == expected
        assert [key for found in pages for key in found] == countable
        assert _course(answer) == _reference(keys, scene.writer.id, params)


def test_the_answer_says_whether_the_backfill_is_done_and_has_no_page_without_a_course(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`history_page.prepared` is false when any page was read before the backfill was done; no `history_page` without
    a span; a caller without subscriptions gets an empty course."""
    monkeypatch.setattr(coursepages, "PAGE", 4)
    scene = _Scene(keys, 5)
    scene.first()
    params = _params(scene)
    total = len(_countable(scene))
    assert _get(scene.writer, params)["history_page"] == _whole(total, prepared=False)
    read = stepcourse.read
    turns: list[int] = []

    def filled_after_the_first(*args: Any, **kwargs: Any) -> stepcourse.Read:
        found = read(*args, **kwargs)
        if not turns:
            filled(keys.hub)
        turns.append(found.prepared)
        return found

    monkeypatch.setattr(stepcourse, "read", filled_after_the_first)
    assert _get(scene.writer, params)["history_page"] == _whole(total, prepared=False)
    assert turns == [False] + [True] * (len(turns) - 1)
    assert len(turns) > 1
    assert _get(scene.writer, params)["history_page"] == _whole(total)
    assert "history_page" not in _get(scene.writer, {"names": scene.query["names"]})
    stranger = keys.bill.meter.scene.stranger
    empty = _get(stranger, {key: value for key, value in params.items() if key != "names"})
    assert empty["history_page"] == _whole(0)
    assert empty["general"]["history"]["lines"] == []


@pytest.mark.parametrize(
    "longest",
    [(timedelta(seconds=history.MAX_POINTS * 300), 300), (timedelta(days=MAX_DAYS), 21_600)],
    ids=["most steps", "most days"],
)
def test_the_longest_course_without_an_end_is_answered_while_the_clock_goes_on(
    keys: Keys, scene: _Scene, longest: tuple[timedelta, int]
) -> None:
    """Without `until` the span ends at the request that left the order. It is as long as the hub allows then and too
    long a moment later; the requests that fetch its answer are not measured by the clock again, a new one is."""
    length, step = longest
    params = {"since": format_time(keys.hub.clock() - length), "step": str(step)}
    browser = scene.writer.browser
    order = browser.get(SUMMARY, params=params, extensions={"one_answer": True}).json()["order"]["id"]
    until = keys.hub.clock()
    keys.hub.clock.advance(7)
    answer = _get(scene.writer, {**params, "order": order})
    assert parse_time(answer["general"]["history"]["until"]) >= until
    assert browser.get(SUMMARY, params=params).status_code == 400


def _value(rng: random.Random) -> float:
    kind = rng.randrange(4)
    if kind == 0:
        return rng.uniform(0, 100)
    if kind == 1:
        return rng.choice([0.1, 0.2, 0.3, 1e16, -1e16, 1e-16, -0.0, 0.0])
    if kind == 2:
        return float(rng.randint(0, 100))
    return rng.randint(0, 100)


def _values(rng: random.Random) -> list[float]:
    return [_value(rng) for _ in range(rng.randint(0, 40))]


def test_a_row_of_no_line_and_a_row_without_steps_add_nothing(keys: Keys) -> None:
    """`stepcourse.Sums.add`: a row whose category and provider is none of the lines adds to no line, a row without
    anything read adds no figure; every value of the course stays null."""
    now = keys.hub.clock()
    span = summary.checked(_window(now, 3600, 300), now).span
    assert span is not None
    grid = stepcourse.grid(span, now)
    found: Any = SimpleNamespace(grid=grid, span=span, labels={}, label_order=[], records={})

    def row(category: str) -> summary.Row:
        return summary.Row(
            key=new_id(),
            source="record",
            category=category,
            verdict="verified",
            reading=None,
            usage=None,
            fable_usage=None,
            fable_windows=None,
            name=None,
            entry=None,
            by_file=False,
            blocked=False,
        )

    sums = stepcourse.Sums.of(grid, [("workspace", "claude")], (False, True))
    sums.add(found, [row("view"), row("workspace")])
    charts = sums.charts(grid, span)
    for fable in (False, True):
        [line] = charts[fable]["lines"]
        assert line["values"] == [None] * grid.count


def test_the_running_sum_is_the_interpreters_sum_over_any_split(monkeypatch: pytest.MonkeyPatch) -> None:
    """`stepcourse.Running` over the values given one at a time is `sum` of their list - floats, ints and both, signed
    zeros, magnitudes that cancel and an overflow - so pages sum like one answer; without the compensation (before
    Python 3.12) it is the plain left fold."""
    rng = random.Random(2469)
    cases = [_values(rng) for _ in range(400)]
    cases += [[1e308, 1e308, -1e308], [-0.0], [-0.0, -0.0], [3, 4], [3, 0.5, 2], [0.1] * 10, [1e16, 1.0, -1e16]]
    for values in cases:
        running = stepcourse.Running()
        for value in values:
            running.add(value)
        found, expected = running.value(), sum(values)
        assert repr(found) == repr(expected), values
    monkeypatch.setattr(stepcourse, "COMPENSATED", False)
    for values in cases:
        running = stepcourse.Running()
        for value in values:
            running.add(value)
        assert repr(running.value()) == repr(functools.reduce(operator.add, values, 0)), values
