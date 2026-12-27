"""U-HUB-subscriptions (the course of the summary in pages, ADR-2469, SUB-COURSE-PAGED;
`agent_hub.subscriptions.coursepages`): `GET /v1/me/subscriptions/summary` with a span reads the
prepared rows of one page of subscriptions per request and sums it with the pages before. Every page's course is the one
function computed from every sample for the subscriptions of the pages so far (`_reference` of
`test_subscription_step_course.py` with their number), the last page's for all of them; every subscription is read in
exactly one page; a cursor the hub does not continue - a subscription added or removed between two pages, a cursor
asked twice, of another caller, of another variant, expired or evicted - starts a new pass, named `restarted`."""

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
from tests.platform.hub.models.steps_support import drained, filled
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_step_course import _reference, _Scene, _window
from tests.platform.hub.models.test_subscription_summary import _record, _use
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
    """The keys of the rows of every page the hub selects, in the order of the requests."""
    selected: list[list[str]] = []
    select = coursepages.select

    def spy(*args: Any, **kwargs: Any) -> coursepages.Page:
        page = select(*args, **kwargs)
        selected.append([row.key for row in page.rows])
        return page

    monkeypatch.setattr(coursepages, "select", spy)
    return selected


def _params(scene: _Scene, seconds: int = 86_400, step: int = 300) -> dict[str, str]:
    return {"names": scene.query["names"], **_window(scene.keys.hub.clock(), seconds, step)}


def _get(actor: Any, params: dict[str, str], cursor: str | None = None) -> dict[str, Any]:
    answer = actor.browser.get(SUMMARY, params=params if cursor is None else {**params, "cursor": cursor})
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


@pytest.mark.parametrize("size", [1, 2, 5])
def test_every_page_is_the_course_of_the_pages_so_far_and_each_subscription_comes_once(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    monkeypatch.setattr(coursepages, "PAGE", size)
    countable = _countable(scene)
    assert len(countable) > 5
    for seconds, step in ((86_400, 300), (604_800, 1800), (7_776_000, 21_600)):
        params = _params(scene, seconds, step)
        pages.clear()
        answer = _get(scene.writer, params)
        turn = 1
        while True:
            page = answer["history_page"]
            counted = min(turn * size, len(countable))
            assert page == {**page, "counted": counted, "total": len(countable), "restarted": False}
            assert _course(answer) == _reference(keys, scene.writer.id, params, counted), (size, step, turn)
            if page["next"] is None:
                break
            assert counted < len(countable)
            answer = _get(scene.writer, params, page["next"])
            turn += 1
        assert turn == -(-len(countable) // size)
        # every subscription in exactly one page, in the order of the rows
        assert [key for found in pages for key in found] == countable
        assert _course(answer) == _reference(keys, scene.writer.id, params)


def test_the_page_boundaries(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page as large as the rows, one less and one more: one or two pages, each subscription once."""
    total = len(_countable(scene))
    params = _params(scene)
    for size, expected in ((total, 1), (total - 1, 2), (total + 1, 1)):
        monkeypatch.setattr(coursepages, "PAGE", size)
        pages.clear()
        answer = _get(scene.writer, params)
        while answer["history_page"]["next"] is not None:
            answer = _get(scene.writer, params, answer["history_page"]["next"])
        assert len(pages) == expected
        assert sorted(key for found in pages for key in found) == sorted(_countable(scene))
        assert answer["history_page"]["counted"] == total
        assert _course(answer) == _reference(keys, scene.writer.id, params)


def _shared(scene: _Scene) -> str:
    """A new record of another owner shared with the caller's organization, with samples."""
    meter = scene.keys.bill.meter
    record = new_id()
    _record(meter, scene.reader, record)
    _use(meter, scene.reader, record, pool=False, orgs=[scene.keys.org])
    scene.record(record, scene.reader.id, scene.moments(timedelta(0), timedelta(days=2), 4))
    return record


@pytest.mark.parametrize("change", ["added", "removed"])
def test_a_subscription_added_or_removed_between_pages_starts_the_course_again(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setattr(coursepages, "PAGE", 3)
    params = _params(scene)
    first = _get(scene.writer, params)
    assert first["history_page"]["next"] is not None
    if change == "added":
        _shared(scene)
        drained(keys.hub)  # the steps its requests left after a gap, as the job subscriptions.fill_gaps writes them
    else:
        keys.bill.meter.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", scene.shared)
    countable = _countable(scene)
    pages.clear()
    answer = _get(scene.writer, params, first["history_page"]["next"])
    # the cursor's pass counted other subscriptions: a new pass from its first page, nothing counted twice or missed
    assert answer["history_page"]["restarted"] is True
    assert answer["history_page"]["counted"] == 3
    assert answer["history_page"]["total"] == len(countable)
    assert _course(answer) == _reference(keys, scene.writer.id, params, 3)
    while answer["history_page"]["next"] is not None:
        answer = _get(scene.writer, params, answer["history_page"]["next"])
        assert answer["history_page"]["restarted"] is False
    assert [key for found in pages for key in found] == countable
    assert _course(answer) == _reference(keys, scene.writer.id, params)


def test_a_cursor_the_hub_does_not_continue_starts_a_new_pass(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked twice, unknown, of another caller, with another variant or span, expired and evicted."""
    monkeypatch.setattr(coursepages, "PAGE", 2)
    params = _params(scene)
    first = _get(scene.writer, params)["history_page"]["next"]
    second = _get(scene.writer, params, first)
    assert second["history_page"] == {**second["history_page"], "counted": 4, "restarted": False}
    again = _get(scene.writer, params, first)
    assert again["history_page"] == {**again["history_page"], "counted": 2, "restarted": True}
    unknown = _get(scene.writer, params, "A" * 22 + ".2")
    assert unknown["history_page"]["restarted"] is True
    # another caller's cursor: its own new pass, never the other's sums
    cursor = _get(scene.writer, params)["history_page"]["next"]
    other = _get(scene.reader, {key: value for key, value in params.items() if key != "names"}, cursor)
    assert other["history_page"]["restarted"] is True
    assert other["history_page"]["counted"] <= 2
    cursor = _get(scene.writer, params)["history_page"]["next"]
    fable = scene.writer.browser.get(SUMMARY, params={**params, "variant": "fable", "cursor": cursor}).json()
    assert fable["history_page"]["restarted"] is True
    week = _params(scene, 604_800, 1800)
    assert _get(scene.writer, week, cursor)["history_page"]["restarted"] is True
    # expired: no page for longer than the pass is kept
    clock = [1000.0]
    monkeypatch.setattr(coursepages, "monotonic", lambda: clock[0])
    cursor = _get(scene.writer, params)["history_page"]["next"]
    clock[0] += coursepages.KEPT_SECONDS + 1
    assert _get(scene.writer, params, cursor)["history_page"]["restarted"] is True
    # evicted: more passes than the hub keeps
    monkeypatch.setattr(coursepages, "PASSES", 1)
    cursor = _get(scene.writer, params)["history_page"]["next"]
    _get(scene.writer, week)
    assert _get(scene.writer, params, cursor)["history_page"]["restarted"] is True


def test_a_malformed_cursor_or_one_without_a_course_is_refused(scene: _Scene) -> None:
    params = _params(scene)
    for cursor in ("x", "A" * 22, "A" * 21 + ".2", "A" * 22 + ".02", "A" * 22 + ".-1"):
        answer = scene.writer.browser.get(SUMMARY, params={**params, "cursor": cursor}, extensions={"contract": False})
        assert answer.status_code == 400, cursor
        assert answer.json()["detail"]["pointers"] == ["/cursor"]
    answer = scene.writer.browser.get(SUMMARY, params={"cursor": "A" * 22 + ".2"})
    assert answer.status_code == 400
    assert answer.json()["detail"]["pointers"] == ["/cursor"]


def test_every_page_says_whether_the_backfill_is_done_and_there_is_none_without_a_course(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`history_page.prepared` is false on every page of a pass a page of which was read before the backfill was done,
    and true on a pass read after it; no `history_page` without a span; a caller without subscriptions gets one empty
    page."""
    monkeypatch.setattr(coursepages, "PAGE", 4)
    scene = _Scene(keys, 5)
    scene.first()
    params = _params(scene)
    total = len(_countable(scene))
    first = _get(scene.writer, params)["history_page"]
    assert first == {**first, "counted": 4, "total": total, "restarted": False, "prepared": False}
    filled(keys.hub)
    second = _get(scene.writer, params, first["next"])["history_page"]
    assert second == {**second, "counted": 8, "restarted": False, "prepared": False}
    page = _get(scene.writer, params)["history_page"]
    while page["next"] is not None:
        assert page["prepared"] is True
        page = _get(scene.writer, params, page["next"])["history_page"]
    assert page == {"next": None, "counted": total, "total": total, "restarted": False, "prepared": True}
    assert "history_page" not in _get(scene.writer, {"names": scene.query["names"]})
    stranger = keys.bill.meter.scene.stranger
    empty = _get(stranger, {key: value for key, value in params.items() if key != "names"})
    assert empty["history_page"] == {"next": None, "counted": 0, "total": 0, "restarted": False, "prepared": True}


def test_a_course_asked_for_without_an_end_keeps_the_end_of_its_first_page(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2721: without `until` the span ends now, so while the clock moves between the pages each of them
    names another end; the pass goes on all the same, over the span of its first page."""
    monkeypatch.setattr(coursepages, "PAGE", 3)
    asked = _params(scene)
    until = format_time(keys.hub.clock())
    params = {name: value for name, value in asked.items() if name != "until"}
    countable = _countable(scene)
    answer = _get(scene.writer, params)
    span = [answer["general"]["history"][name] for name in ("since", "until", "step")]
    turns = 1
    while answer["history_page"]["next"] is not None:
        assert turns <= len(countable)
        keys.hub.clock.advance(7)
        answer = _get(scene.writer, params, answer["history_page"]["next"])
        assert answer["history_page"]["restarted"] is False
        assert [answer["general"]["history"][name] for name in ("since", "until", "step")] == span
        turns += 1
    assert [key for found in pages for key in found] == countable
    assert parse_time(span[1]) >= parse_time(until)
    # a page asked for with an end does not continue a pass without one
    cursor = _get(scene.writer, params)["history_page"]["next"]
    assert _get(scene.writer, {**params, "until": until}, cursor)["history_page"]["restarted"] is True


@pytest.mark.parametrize(
    "longest",
    [(timedelta(seconds=history.MAX_POINTS * 300), 300), (timedelta(days=MAX_DAYS), 21_600)],
    ids=["most steps", "most days"],
)
def test_the_longest_course_without_an_end_comes_in_all_of_its_pages(
    keys: Keys, scene: _Scene, pages: list[list[str]], monkeypatch: pytest.MonkeyPatch, longest: tuple[timedelta, int]
) -> None:
    """Review 2 of #2897: the span is as long as the hub allows at the first page; checked against the clock of a
    later page it was too long (`400 request_invalid`). Its pages are checked against the end of their pass, also when
    the pass starts again; a new course of that span is refused by then."""
    monkeypatch.setattr(coursepages, "PAGE", 3)
    length, step = longest
    since = format_time(keys.hub.clock() - length)
    params = {"names": scene.query["names"], "since": since, "step": str(step)}
    countable = _countable(scene)
    pages.clear()
    answer = _get(scene.writer, params)
    first = answer["history_page"]["next"]
    span = [answer["general"]["history"][name] for name in ("since", "until", "step")]
    while answer["history_page"]["next"] is not None:
        keys.hub.clock.advance(7)
        cursor = answer["history_page"]["next"]
        answer = _get(scene.writer, params, cursor)
        assert answer["history_page"]["restarted"] is False
        assert [answer["general"]["history"][name] for name in ("since", "until", "step")] == span
    assert [key for found in pages for key in found] == countable
    # the pass is over: its cursor names no end any more, and the span is too long now
    refused = scene.writer.browser.get(SUMMARY, params={**params, "cursor": first})
    assert refused.status_code == 400
    # a pass that starts again keeps the end
    params["since"] = format_time(keys.hub.clock() - length)
    first = _get(scene.writer, params)["history_page"]["next"]
    keys.hub.clock.advance(7)
    second = _get(scene.writer, params, first)
    span = [second["general"]["history"][name] for name in ("since", "until", "step")]
    again = _get(scene.writer, params, first)
    assert again["history_page"]["restarted"] is True
    assert [again["general"]["history"][name] for name in ("since", "until", "step")] == span


@pytest.mark.parametrize("change", ["since", "step"])
def test_a_cursor_with_another_span_without_an_end_starts_a_pass_that_ends_now(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The reviews of #2958: only a page that asks for the span of its cursor's pass ends where the pass does. Another
    `since`, here one after that end, or another `step` starts a pass that ends now and is never refused. The clock goes
    on by more than the longer step, so the end of the old pass, rounded to that step, is over as well."""
    monkeypatch.setattr(coursepages, "PAGE", 3)
    params = {name: value for name, value in _params(scene).items() if name != "until"}
    first = _get(scene.writer, params)
    keys.hub.clock.advance(2000)
    now = keys.hub.clock()
    other = {"since": format_time(now - timedelta(seconds=60))} if change == "since" else {"step": "1800"}
    answer = _get(scene.writer, {**params, **other}, first["history_page"]["next"])
    assert answer["history_page"]["restarted"] is True
    assert parse_time(answer["general"]["history"]["until"]) >= now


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
