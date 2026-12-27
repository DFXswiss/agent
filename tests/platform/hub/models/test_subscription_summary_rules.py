"""U-HUB-subscriptions (summary, SUB-SUMMARY, ADR-091 sections 3-3d): the rules of `agent_hub.subscriptions.summary`
one by one - the query, the rows of records and token files, the one figure of a subscription with its factors, the
totals per category and provider, the orders of "Sorted by", the preview of the next 7 days and the course. The route
with a real PostgreSQL is `test_subscription_summary.py`."""

from __future__ import annotations

import gc
import itertools
import random
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from agent_hub import collector
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import history, stepcourse, steps, summary
from agent_hub.subscriptions.summary import (
    FULLEST,
    UNVERIFIABLE,
    VERIFIED,
    VIEW,
    WORKSPACE,
    FileSample,
    Reading,
    RecordSample,
    Row,
    Usage,
    Window,
)

NOW = summary.ms_of(parse_time("2026-11-21T12:00:00.000Z"))
H = 3_600_000
ID = "0193002d-0000-7000-8000-000000000001"
OTHER = "0193002d-0000-7000-8000-000000000002"


def win(name: str, used: float, resets: int | None = None) -> Window:
    return Window(name, used, resets)


def row(
    key: str = ID,
    *windows: Window,
    state: str | None = "usable",
    release: int | None = None,
    category: str = WORKSPACE,
    verdict: str = VERIFIED,
    at: int = NOW - 60_000,
    unreadable: bool = False,
    read: bool = True,
    fable: Usage | None = None,
    name: str | None = None,
) -> Row:
    usage = None if state is None else Usage(state, None, release)
    return Row(
        key=key,
        source="record",
        category=category,
        verdict=verdict,
        reading=Reading(at, unreadable, tuple(windows)) if read else None,
        usage=usage,
        fable_usage=fable if fable is not None else usage,
        fable_windows=None,
        name=name,
        entry=None,
    )


def entry(label: str, state: str = "usable", **fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "label": label,
        "state": state,
        "readable": True,
        "used_percent": 40,
        "resets_at": "2026-11-21T14:00:00.000Z",
        "limited_at": None,
        "until": None,
        "fetched_at": "2026-11-21T11:59:00.000Z",
        "fable": {"used_percent": 60, "resets_at": "2026-11-22T12:00:00.000Z", "release": None},
    }
    found.update(fields)
    return found


# --- the query ---


def test_the_query_brings_the_names_and_the_span_and_no_verdict_of_the_client() -> None:
    now = parse_time("2026-11-21T12:00:00.000Z")
    # `skip` and `unloaded` of older clients are not read (owner rule 2026-12-10): not even checked
    found = summary.checked(
        {"skip": "not-an-id", "unloaded": OTHER, "names": f"{ID}:{'a' * 16},{OTHER}:{'b' * 16}", "since": None}, now
    )
    assert (found.names, found.span) == ({ID: "a" * 16, OTHER: "b" * 16}, None)
    assert not hasattr(found, "skip")
    assert not hasattr(found, "unloaded")
    empty = summary.checked({"skip": "", "names": None}, now)
    assert empty.names == {}
    span = summary.checked({"since": "2026-11-21T11:00:00.000Z", "step": "300"}, now).span
    assert span is not None
    assert (span.since, span.until, span.step) == (now - timedelta(hours=1), now, 300)
    # the chart's preview as long as its range (`ahead`, seconds), only with a span
    assert empty.ahead is None
    ahead = summary.checked({"since": "2026-11-21T11:00:00.000Z", "step": "300", "ahead": "3600"}, now).ahead
    assert ahead == 3_600_000


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"names": ",".join([f"{ID}:{'a' * 16}"] * (MAX_SUBSCRIPTIONS + 1))}, "/names"),
        ({"names": ID}, "/names"),
        ({"names": f"{ID}:{'A' * 16}"}, "/names"),
        ({"names": f"x:{'a' * 16}"}, "/names"),
        ({"names": f"{ID}:{'a' * 16},{ID}:{'b' * 16}"}, "/names"),
        ({"until": "2026-11-21T11:00:00.000Z"}, "/since"),
        ({"since": "2026-11-21T11:00:00.000Z"}, "/step"),
        ({"ahead": "3600"}, "/ahead"),
        ({"since": "2026-11-21T11:00:00.000Z", "step": "300", "ahead": "0"}, "/ahead"),
        ({"since": "2026-11-21T11:00:00.000Z", "step": "300", "ahead": str(92 * 86_400 + 1)}, "/ahead"),
        # SUB-VARIANT: only `general` or `fable`
        ({"variant": "both"}, "/variant"),
        ({"variant": ""}, "/variant"),
    ],
)
def test_a_malformed_query_is_refused_with_its_pointer(params: dict[str, str], pointer: str) -> None:
    with pytest.raises(HubError) as raised:
        summary.checked(params, parse_time("2026-11-21T12:00:00.000Z"))
    assert (raised.value.code, raised.value.detail) == ("request_invalid", {"pointers": [pointer]})


def test_a_name_is_recognised_by_its_key_in_lower_case() -> None:
    assert summary.name_key("Seat-A") == summary.name_key("seat-a") == summary.name_key("SEAT-a")
    assert len(summary.name_key("x")) == 16
    assert summary.name_key("x") != summary.name_key("y")
    assert summary.when(None) is None
    assert summary.ms(None) is None
    assert summary.when(NOW) == "2026-11-21T12:00:00.000Z"


# --- the rows ---


def test_a_reading_and_a_state_as_the_list_names_them() -> None:
    assert summary.reading_of(None) is None
    assert summary.usage_of(None) is None
    found = summary.reading_of(
        {
            "fetched_at": "2026-11-21T11:00:00.000Z",
            "unreadable": False,
            "windows": [
                {"window": "weekly:Fable", "used_percent": 5, "resets_at": None},
                {"window": "seven_day", "used_percent": 10, "resets_at": "2026-11-22T12:00:00.000Z"},
                {"window": "odd window", "used_percent": 99, "resets_at": None},
                {"window": "five_hour", "used_percent": 20, "resets_at": None},
            ],
        }
    )
    assert found is not None
    assert [window.window for window in found.windows] == ["five_hour", "seven_day", "weekly:Fable"]
    assert found.windows[1].resets == NOW + 24 * H
    exhausted = {"usable": False, "binding": "weekly:Fable", "release": "2026-11-21T13:00:00.000Z"}
    # the week of Fable binds only for Fable; another binding the rule cannot name is none
    assert summary.usage_of(exhausted) == Usage("exhausted", None, NOW + H)
    assert summary.usage_of(exhausted, fable=True) == Usage("exhausted", "weekly:Fable", NOW + H)
    assert summary.usage_of({"usable": True, "binding": "seven_day", "release": None}) == Usage(
        "usable", "seven_day", None
    )
    assert summary.usage_of({"usable": True, "binding": None, "release": None}, fable=True) == Usage(
        "usable", None, None
    )


def test_a_token_file_is_a_row_of_its_fullest_window_and_its_fable_state() -> None:
    usable = summary.file_row(entry("seat-a"))
    assert (usable.key, usable.source, usable.category, usable.name) == ("operator:seat-a", "operator", WORKSPACE, None)
    assert usable.reading == Reading(NOW - 60_000, False, (Window(FULLEST, 40, NOW + 2 * H),))
    assert usable.usage == Usage("usable", FULLEST, None)
    assert usable.fable_usage == Usage("usable", FULLEST, None)
    assert usable.fable_windows == (Window(FULLEST, 60, NOW + 24 * H),)
    # exhausted until a time; for Fable the later of it and the release of its used-up window
    used_up = summary.file_row(
        entry(
            "seat-b",
            "exhausted",
            until="2026-11-21T13:00:00.000Z",
            fable={"used_percent": 100, "resets_at": None, "release": "2026-11-21T15:00:00.000Z"},
        )
    )
    assert used_up.usage == Usage("exhausted", FULLEST, NOW + H)
    assert used_up.fable_usage == Usage("exhausted", FULLEST, NOW + 3 * H)
    # usable but its week of Fable used up: exhausted for Fable only
    fable_only = summary.file_row(
        entry("seat-c", fable={"used_percent": 100, "resets_at": None, "release": "2026-11-21T15:00:00.000Z"})
    )
    assert (fable_only.usage.state, fable_only.fable_usage) == ("usable", Usage("exhausted", FULLEST, NOW + 3 * H))  # type: ignore[union-attr]
    # exhausted without a known end: no release
    unknown = summary.file_row(entry("seat-d", "exhausted"))
    assert (unknown.usage, unknown.fable_usage) == (
        Usage("exhausted", FULLEST, None),
        Usage("exhausted", FULLEST, None),
    )
    # a state that is neither counts as neither; nothing measured, never read
    blocked = summary.file_row(
        entry(
            "seat-e",
            "blocked",
            used_percent=None,
            fetched_at=None,
            readable=False,
            fable={"used_percent": None, "resets_at": None, "release": None},
        )
    )
    assert (blocked.reading, blocked.usage, blocked.fable_usage, blocked.fable_windows) == (
        None,
        Usage("other", None, None),
        Usage("other", None, None),
        (),
    )
    assert summary.file_row(entry("seat-f", readable=False)).reading.unreadable  # type: ignore[union-attr]


def test_the_switch_fable_keeps_the_windows_fable_use_counts_in() -> None:
    fable_usage = Usage("exhausted", "weekly:Fable", NOW + H)
    record = row(
        ID,
        win("five_hour", 10),
        win("seven_day", 20),
        win("weekly:Fable", 30),
        win("weekly:opus", 50),
        fable=fable_usage,
    )
    off, on = summary.for_fable([record], False)[0], summary.for_fable([record], True)[0]
    assert [window.window for window in off.reading.windows] == ["five_hour", "seven_day", "weekly:opus"]  # type: ignore[union-attr]
    assert off.usage == record.usage
    assert [window.window for window in on.reading.windows] == ["five_hour", "seven_day", "weekly:Fable"]  # type: ignore[union-attr]
    assert on.usage == fable_usage
    file = summary.file_row(entry("seat-a"))
    assert summary.for_fable([file], True)[0].reading.windows == file.fable_windows  # type: ignore[union-attr]
    unmeasured = row(OTHER, read=False, fable=fable_usage)
    assert summary.for_fable([unmeasured], True)[0].usage == fable_usage
    assert summary.for_fable([unmeasured], False)[0] == unmeasured


def test_a_token_file_named_like_a_record_is_that_record() -> None:
    read = {"fetched_at": "2026-11-21T11:00:00.000Z"}
    files = summary.newest_files(
        [
            [entry("seat-a", fetched_at=None), entry("seat-b", **read)],
            # the newer read of a second organization wins, an older or equal one does not
            [entry("seat-a", **read), entry("seat-b", fetched_at=None)],
            [entry("seat-a", used_percent=1, **read)],
        ]
    )
    assert [(item["label"], item["fetched_at"], item["used_percent"]) for item in files] == [
        ("seat-a", read["fetched_at"], 40),
        ("seat-b", read["fetched_at"], 40),
    ]
    unread = row(ID, read=False, name=summary.name_key("SEAT-A"), state=None)
    measured = row(OTHER, win("seven_day", 1), name=summary.name_key("seat-b"))
    found = summary.subscription_rows([unread, measured], [*files, entry("seat-c")])
    # the record without a reading takes the file's; one with its own keeps it; another file is listed
    assert [item.key for item in found] == [ID, OTHER, "operator:seat-c"]
    assert found[0].reading.windows[0].window == FULLEST  # type: ignore[union-attr]
    assert found[0].usage.state == "usable"  # type: ignore[union-attr]
    assert found[1] == measured


# --- one subscription ---


def test_the_factors_of_a_figure_bind_only_the_fuller_week() -> None:
    windows = [win("weekly:Fable", 40), win("seven_day", 40), win("five_hour", 50, NOW - 1), win("five_hour", 99)]
    found = summary.factors(windows, NOW)
    # once each, ordered; a passed reset is free again; on a tie the week of Fable binds
    assert [(f.window.window, f.free, f.reset, f.binds) for f in found] == [
        ("five_hour", 100.0, True, True),
        ("seven_day", 60.0, False, False),
        ("weekly:Fable", 60.0, False, True),
    ]
    assert [f.binds for f in summary.factors([win("seven_day", 70), win("weekly:Fable", 40)], NOW)] == [True, False]
    assert summary.window_product(windows, NOW) == pytest.approx(60.0)
    assert summary.window_product([win("weekly:opus", 10)], NOW) is None
    assert [window.window for window in summary.uncounted([win("weekly:opus", 1), win("seven_day", 1)])] == [
        "weekly:opus"
    ]
    assert summary.free_percent(120, None, NOW) == 0.0


def test_the_tightest_reset_is_the_one_of_the_least_left_and_on_a_tie_the_later() -> None:
    assert summary.tightest_reset([win("five_hour", 80, NOW + H), win("seven_day", 20, NOW + 9 * H)], NOW) == NOW + H
    assert (
        summary.tightest_reset([win("five_hour", 50, NOW + H), win("seven_day", 50, NOW + 9 * H)], NOW) == NOW + 9 * H
    )
    assert summary.tightest_reset([win("five_hour", 50, None), win("seven_day", 50, NOW + 9 * H)], NOW) == NOW + 9 * H
    assert summary.tightest_reset([win("five_hour", 50, NOW + H), win("seven_day", 50, None)], NOW) == NOW + H
    assert summary.tightest_reset([], NOW) is None


def test_the_one_figure_of_a_subscription() -> None:
    usable = row(ID, win("five_hour", 50, NOW + H), win("seven_day", 50, NOW + 5 * H))
    assert summary.account_free(usable, NOW) == summary.Figure(25.0, True, NOW + 5 * H)
    exhausted = row(ID, win("five_hour", 100, NOW + H), state="exhausted", release=NOW + H)
    assert summary.account_free(exhausted, NOW) == summary.Figure(0.0, False, NOW + H)
    # a release that has passed is unknown; an exhausted one counts without a reading too
    assert summary.account_free(replace(exhausted, reading=None, usage=Usage("exhausted", None, NOW - 1)), NOW) == (
        summary.Figure(0.0, False, None)
    )
    assert summary.account_free(row(ID, win("seven_day", 1), state=None), NOW) is None
    assert summary.account_free(row(ID, read=False), NOW) is None
    assert summary.account_free(row(ID, win("seven_day", 1), unreadable=True), NOW) is None
    assert summary.account_free(row(ID, win("weekly:opus", 1)), NOW) is None
    assert summary.account_free(row(ID, win("seven_day", 1), state="other"), NOW) == summary.Figure(0.0, False, None)


# --- totals ---


def _rows() -> list[Row]:
    return [
        row("a", win("seven_day", 50, NOW + 5 * H), at=NOW - 2 * H),
        row("b", win("seven_day", 100, NOW + 3 * H), state="exhausted", release=NOW + 3 * H),
        row("c", win("seven_day", 100, NOW + H), state="exhausted", release=NOW + H),
        row("d", read=False),
        row("e", win("seven_day", 10), unreadable=True),
        row("f", win("weekly:opus", 10)),
        row("g", win("seven_day", 10), verdict=UNVERIFIABLE, state=None),
        row("h", win("seven_day", 20, NOW + 2 * H), category=VIEW),
    ]


def test_the_totals_of_a_category() -> None:
    """Every call has the rows of one category, as `sections` gives them: the workspace ones, then the one only to
    look at."""
    workspace = [found for found in _rows() if found.category == WORKSPACE]
    found = summary.totals(workspace, NOW)
    assert found["headline"] == {
        "free_percent": pytest.approx(50 / 3),
        "accounts": 3,
        "measured_at": summary.when(NOW - 2 * H),
    }
    assert {
        key: found[key] for key in ("unreadable", "counted", "view_only", "unverifiable", "usable", "next_release")
    } == {
        "unreadable": 1,
        "counted": 6,
        "view_only": 0,
        "unverifiable": 1,
        "usable": 4,
        "next_release": summary.when(NOW + H),
    }
    assert [(item["key"], item["left"]) for item in found["subscriptions"]] == [
        ("a", None),
        ("b", None),
        ("c", None),
        ("d", "unmeasured"),
        ("e", "unreadable"),
        ("f", "no-figure"),
        ("g", "unverifiable"),
    ]
    # what no client counts itself: how many it holds, how many ask the caller, how many are left out and why
    assert (found["total"], found["asking"]) == (7, 0)
    assert found["left_out"] == {"unverifiable": 1, "unmeasured": 1, "unreadable": 1, "no-figure": 1}
    asking = summary.totals([replace(item, asks=item.key in "ad") for item in workspace], NOW)
    assert (asking["total"], asking["asking"]) == (7, 2)
    view = summary.totals([found for found in _rows() if found.category == VIEW], NOW)
    assert view["headline"]["free_percent"] == 80.0
    assert view["headline"]["accounts"] == 1
    assert (view["counted"], view["view_only"], view["usable"]) == (0, 1, 0)
    assert [(item["key"], item["left"]) for item in view["subscriptions"]] == [("h", None)]
    assert summary.totals([row("x", read=False)], NOW)["headline"] is None
    assert summary.totals([], NOW)["next_release"] is None


def test_the_sections_and_the_lines_of_the_page() -> None:
    found = summary.sections(_rows(), NOW)
    assert [section["category"] for section in found] == [WORKSPACE, VIEW]
    assert [group["provider"] for group in found[0]["groups"]] == ["claude"]
    assert found[1]["headline"]["free_percent"] == 80.0
    assert summary.line_totals(_rows(), NOW) == {
        (WORKSPACE, "claude"): pytest.approx(50 / 3),
        (VIEW, "claude"): 80.0,
    }
    assert summary.sections([row("h", category=VIEW, read=False)], NOW)[0]["category"] == VIEW


def test_the_orders_of_sorted_by() -> None:
    rows = [
        row("usable-low", win("seven_day", 90)),
        row("unknown", read=False),
        row("later", win("seven_day", 100), state="exhausted", release=NOW + 3 * H),
        row("never", win("seven_day", 100), state="exhausted"),
        row("sooner", win("seven_day", 100), state="exhausted", release=NOW + H),
        row("usable-high", win("seven_day", 10)),
    ]
    found = summary.orders(rows, NOW)
    # the three used up have one figure (0 %): one rank, the client orders them by name
    assert [(item["key"], item["rank"]) for item in found["least_free"]] == [
        ("later", 0),
        ("never", 0),
        ("sooner", 0),
        ("usable-low", 1),
        ("usable-high", 2),
        ("unknown", 3),
    ]
    # usable now: one rank; then by the time usable again, an unknown time after them, none last
    assert [(item["key"], item["rank"]) for item in found["usable_again"]] == [
        ("usable-low", 0),
        ("usable-high", 0),
        ("sooner", 1),
        ("later", 2),
        ("never", 3),
        ("unknown", 4),
    ]


# --- preview ---


def test_the_preview_recovers_at_the_resets_and_releases() -> None:
    rows = [
        row("a", win("five_hour", 100, NOW + H), win("seven_day", 50, NOW + 2 * H), state="exhausted", release=NOW + H),
        # exhausted without a counted window: 0 % until its release, then without a figure, as the page counts it
        row("b", win("weekly:opus", 100), state="exhausted", release=NOW + H),
        # a change after the preview is no point
        row("c", win("seven_day", 0, NOW + 8 * 24 * H)),
    ]
    lines = [(WORKSPACE, "claude"), (VIEW, "claude")]
    found = summary.preview(rows, lines, NOW)
    assert (found["from"], found["to"]) == (summary.when(NOW), summary.when(NOW + summary.PREVIEW_MS))
    assert found["x"] == [summary.when(NOW), summary.when(NOW + H), summary.when(NOW + 2 * H), found["to"]]
    workspace, view = found["lines"]
    assert workspace["values"] == [pytest.approx(100 / 3), 75.0, 100.0, 100.0]
    assert [item["at"] for item in workspace["milestones"]] == [
        summary.when(NOW + H),
        summary.when(NOW + H),
        summary.when(NOW + 2 * H),
    ]
    assert (view["values"], view["milestones"], view["held"]) == ([None, None, None, None], None, [])
    assert workspace["held"] == []
    # a subscription the page leaves out (here: not measured) has no moment of its own
    assert summary.changes([row("x", read=False, state="exhausted", release=NOW + H)], NOW) == []
    measured = row("x", win("seven_day", 1, NOW + 2 * H), state="exhausted", release=NOW + H)
    assert summary.changes([measured], NOW) == [NOW + H, NOW + 2 * H]
    # a moment at which no line changes is no point of its own
    steady = summary.preview(
        [row("a", win("seven_day", 0)), row("v", win("seven_day", 50, NOW + H), category=VIEW)], lines[:1], NOW
    )
    assert steady["x"] == [summary.when(NOW), steady["to"]]
    assert steady["lines"][0]["milestones"] == [{"mark": mark, "at": summary.when(NOW)} for mark in summary.MARKS]


def test_the_chart_preview_is_as_long_as_the_range() -> None:
    rows = [row("a", win("five_hour", 100, NOW + H), win("seven_day", 50, NOW + 30 * H))]
    lines = [(WORKSPACE, "claude")]
    # 24 hours: the reset in 1 hour is a point, the one in 30 hours lies beyond the end
    day = summary.preview(rows, lines, NOW, 24 * H)
    assert (day["to"], day["x"]) == (
        summary.when(NOW + 24 * H),
        [summary.when(NOW), summary.when(NOW + H), summary.when(NOW + 24 * H)],
    )
    assert day["lines"][0]["values"] == [0.0, 50.0, 50.0]
    assert [mark["at"] for mark in day["lines"][0]["milestones"]] == [summary.when(NOW + H), None, None]
    # the variant: `ahead` only with a length, `preview` keeps the 7 days
    with_ahead = summary.variant(rows, False, NOW, None, 24 * H)
    assert with_ahead["ahead"] == day
    assert with_ahead["preview"]["to"] == summary.when(NOW + summary.PREVIEW_MS)
    assert summary.variant(rows, False, NOW, None)["ahead"] is None


def _many(count: int, seed: int) -> list[Row]:
    """`count` subscriptions of every kind the preview meets, each with resets and a release of its own."""
    chosen = random.Random(seed)
    found = []
    for index in range(count):
        resets = [NOW + chosen.randrange(1, 9 * 24 * 60) * 60_000 for _ in range(3)]
        windows = (
            win("five_hour", chosen.choice([0, 37.5, 100]), resets[0]),
            win("seven_day", chosen.uniform(0, 100), resets[1]),
            win("weekly:fable", chosen.uniform(0, 100), resets[2]),
            win("weekly:opus", 100, NOW + H),
        )
        state = chosen.choice(["usable", "usable", "exhausted", "other", None])
        found.append(
            row(
                f"{index:04d}",
                *(windows if chosen.random() > 0.1 else windows[3:]),
                state=state,
                release=NOW + chosen.randrange(-H, 8 * 24 * H) if state == "exhausted" else None,
                category=chosen.choice([WORKSPACE, WORKSPACE, VIEW]),
                verdict=chosen.choice([VERIFIED] * 8 + [UNVERIFIABLE]),
                unreadable=chosen.random() < 0.05,
                read=chosen.random() > 0.05,
            )
        )
    return found


def _every_moment(rows: list[Row], lines: list[tuple[str, str]]) -> list[list[float | None]]:
    """The values of the lines at every moment of the preview, each computed from all rows anew: at now the page's
    headline (`line_totals`), after it the mean of every subscription's figure then (`outlook_figure`)."""
    end = NOW + summary.PREVIEW_MS
    moments = [NOW, *(at for at in summary.changes(rows, NOW) if at < end), end]
    totals = summary.line_totals(rows, NOW)
    found = []
    for at in moments:
        point: list[float | None] = []
        for category, provider in lines:
            figures = [
                summary.outlook_figure(summary.outlook(item, NOW), at) for item in rows if item.category == category
            ]
            counted = [figure for figure in figures if figure is not None]
            mean = sum(counted) / len(counted) if counted and provider == "claude" else None
            point.append(totals.get((category, provider)) if at == NOW else mean)
        found.append(point)
    return found


@pytest.mark.parametrize("seed", range(5))
def test_the_preview_kept_per_moment_equals_every_moment_computed_anew(seed: int) -> None:
    rows = _many(60, seed)
    lines = [(WORKSPACE, "claude"), (VIEW, "claude"), (WORKSPACE, "other")]
    for fable in (False, True):
        shown = summary.for_fable(rows, fable)
        found = summary.preview(shown, lines, NOW)
        expected = _every_moment(shown, lines)
        # the points the preview keeps are exactly those of the values computed anew at every moment, bit for bit
        points = [list(point) for point in zip(*(line["values"] for line in found["lines"]), strict=True)]
        kept = [expected[0], *(point for previous, point in itertools.pairwise(expected[:-1]) if point != previous)]
        assert points == [*kept, expected[-1]]
        assert found["lines"][2]["values"] == [None] * len(found["x"])


@pytest.mark.timing  # it bounds the time of the figures of 200 subscriptions (CONTRIBUTING: `timing`)
def test_the_figures_of_200_subscriptions_take_little_time() -> None:
    rows = _many(MAX_SUBSCRIPTIONS, 7)
    assert len(summary.changes(rows, NOW)) > MAX_SUBSCRIPTIONS
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    started = time.perf_counter()
    summary.compute(summary.Inputs(rows), summary.checked({}, now), now)
    assert time.perf_counter() - started < 0.5


# --- course ---


def _sample(at: int, used: float, state: Usage | None = None) -> RecordSample:
    usage = state or Usage("usable", None, None)
    return RecordSample(at, Reading(at, False, (win("seven_day", used),)), usage, usage)


def _file(
    at: int, read: int | None, used: float = 40, later: tuple[tuple[int, dict[str, Any]], ...] = ()
) -> FileSample:
    return FileSample(at, entry("seat-a", used_percent=used, fetched_at=summary.when(read)), later)


def _course(
    records: dict[str, RecordSample], files: dict[str, FileSample], rows: list[Row], span: history.Query
) -> dict[bool, Any]:
    """The course of `rows` read from the rows the write path prepares of these newest samples (`steps.stretches`), one
    per record and token file: every step after a sample has its figure from them."""
    grid = stepcourse.grid(span, summary.EPOCH + timedelta(milliseconds=NOW))

    def part(sample: RecordSample | FileSample) -> stepcourse.Part:
        made = steps.stretches(sample)
        starts = [summary.ms_of(start) for start in made["starts"]]
        read = not isinstance(sample, FileSample) or sample.entry["fetched_at"] is not None
        return stepcourse.Part(None, [stepcourse.Newest(sample.at, starts, made["general"], made["fable"], read)])

    found = stepcourse.Read(
        grid,
        span,
        {key: part(sample) for key, sample in records.items()},
        {label: [part(sample)] for label, sample in files.items()},
        list(files),
        True,
    )
    sums = stepcourse.Sums.of(grid, [(WORKSPACE, "claude")], (False, True))
    sums.add(found, rows)
    return sums.charts(grid, span)


def _span(since: int, until: int, step: int = 900) -> history.Query:
    return history.Query(parse_time(summary.when(since) or ""), parse_time(summary.when(until) or ""), step)


def test_a_row_takes_the_samples_that_count_for_it() -> None:
    step = 15 * 60_000
    span = _span(NOW - 2 * step, NOW)

    def values(records: dict[str, RecordSample], files: dict[str, FileSample], item: Row) -> list[float | None]:
        [line] = _course(records, files, [item], span)[False]["lines"]
        found: list[float | None] = line["values"]
        return found

    record = _sample(NOW - 2 * step + 1_000, 10, Usage("exhausted", None, NOW - step + 1_000))
    file = _file(NOW - 2 * step + 1_000, NOW - 2 * step + 1_000)
    # a used-up state whose release passed is usable again
    assert values({ID: record}, {}, row(ID)) == [0.0, 90.0]
    # a record without a sample of its own: the token file named like it; one with a sample: its own
    named = row(ID, name=summary.name_key("Seat-A"))
    assert values({}, {"seat-a": file}, named) == [60.0, 60.0]
    assert values({ID: record}, {"seat-a": file}, named) == [0.0, 90.0]
    # a name no file has, no name, a file without a sample: nothing
    assert values({}, {"seat-a": file}, row(ID, name=summary.name_key("other"))) == [None, None]
    assert values({}, {"seat-a": file}, row(ID)) == [None, None]
    assert values({}, {}, summary.file_row(entry("seat-a"))) == [None, None]
    assert values({}, {"seat-a": file}, summary.file_row(entry("seat-a"))) == [60.0, 60.0]


def test_the_span_the_prepared_rows_hold_for_the_one_asked_for() -> None:
    """`stepcourse.held`: a span on the grid of a kept length is answered as asked; any other one on the grid of the
    longest kept length no longer than the step asked for, else of the shortest that keeps its start; a start before
    every kept step in the longest length."""
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    minute, day = 60_000, 24 * H

    def held(since: int, until: int, step: int) -> tuple[int, int, int]:
        found = stepcourse.held(_span(since, until, step), now)
        assert (found.until - found.since).total_seconds() / found.step <= history.MAX_POINTS or since < NOW - 91 * day
        return summary.ms_of(found.since), summary.ms_of(found.until), found.step

    assert held(NOW - day, NOW + 5 * minute, 300) == (NOW - day, NOW + 5 * minute, 300)
    assert held(NOW - 90 * day, NOW + 6 * H, 21_600) == (NOW - 90 * day, NOW + 6 * H, 21_600)
    # off the grid: outwards
    assert held(NOW - 5 * H + minute, NOW - minute, 300) == (NOW - 5 * H, NOW, 300)
    # a step no length has: the longest kept one below it, never coarser than asked while one holds the start
    assert held(NOW - day, NOW, 600) == (NOW - day, NOW, 300)
    assert held(NOW - 5 * day, NOW, 3_600) == (NOW - 5 * day, NOW, 1_800)
    # a start the length no longer keeps: the shortest one that does
    assert held(NOW - 3 * day, NOW, 900) == (NOW - 3 * day, NOW, 1_800)
    # before every kept step: the longest length
    assert held(NOW - 95 * day, NOW, 86_400)[2] == 21_600


def test_a_token_file_sample_counts_with_its_entry_after_a_reset() -> None:
    later = ((NOW - 30 * 60_000, entry("seat-a", used_percent=5)),)
    sample = _file(NOW - H, NOW - H, 90, later)
    assert summary.entry_at(sample, NOW - 45 * 60_000)["used_percent"] == 90
    assert summary.entry_at(sample, NOW)["used_percent"] == 5


def test_the_course_has_a_gap_where_nothing_was_measured() -> None:
    step = 15 * 60_000
    since = NOW - 3 * step
    span = _span(since, NOW + step)
    charts = _course({ID: _sample(since + 1_000, 50)}, {}, [row(ID), row(OTHER)], span)
    found = charts[False]
    assert found["x"] == [summary.when(since + index * step) for index in range(4)]
    # measured in the first step, at most 30 minutes old at the end of the second, stale after (the step of now ends
    # now); the record without a sample counts nowhere
    assert found["lines"][0]["values"] == [50.0, 50.0, None, None]
    assert charts[True]["lines"][0]["values"] == [50.0, 50.0, None, None]
    assert (found["since"], found["step"]) == (summary.when(since), 900)
    # a token file's sample of a device that never read it measures nothing: a gap in every step
    unread = _course({}, {"seat-a": _file(NOW - 60_000, None)}, [summary.file_row(entry("seat-a"))], span)
    assert unread[False]["lines"][0]["values"] == [None, None, None, None]


def test_a_step_that_starts_after_now_has_no_value() -> None:
    step = 15 * 60_000
    found = _course({ID: _sample(NOW - 60_000, 40)}, {}, [row(ID)], _span(NOW - 2 * step, NOW + 3 * step))
    # the step that holds now (it starts at now) counts, the ones after it are null
    assert found[False]["lines"][0]["values"] == [None, 60.0, 60.0, None, None]


def test_the_figure_of_the_course_is_the_one_of_the_headline() -> None:
    # every kind of row (other states, unread, unreadable, exhausted) at moments around its resets: a sample gives the
    # figure the page shows of the row it measured then
    for item in _many(80, 11):
        if item.reading is None or item.verdict == UNVERIFIABLE:
            continue
        sample = RecordSample(item.reading.at, item.reading, item.usage, item.fable_usage)  # type: ignore[arg-type]
        for at in (NOW, NOW + 3 * H, NOW + 30 * H, NOW + 9 * 24 * H):
            then = replace(
                item, usage=summary.state_at(item.usage, at), fable_usage=summary.state_at(item.fable_usage, at)
            )
            for fable in (False, True):
                shown = summary.for_fable([then], fable)[0]
                assert summary.part_free(shown, at) == summary._part(shown, at)[1]
                assert summary.sample_free(sample, at, fable) == summary.part_free(shown, at)
    file = summary.file_row(entry("seat-a"))  # a token file: its own windows of Fable
    for at in (NOW, NOW + 3 * H, NOW + 30 * H):
        for fable in (False, True):
            shown = summary.for_fable([file], fable)[0]
            assert summary.sample_free(_file(NOW - 60_000, NOW - 60_000), at, fable) == summary.part_free(shown, at)


@pytest.mark.parametrize("seed", range(4))
def test_the_stretches_of_a_sample_give_its_figure_at_every_time(seed: int) -> None:
    """`steps.stretches`: at every time from the sample on the stretch that holds it has the figure the sample gives
    then (`summary.sample_free`), also exactly at a reset or release and just before it."""
    items = [item for item in _many(60, seed) if item.reading is not None and item.usage is not None]
    samples: list[RecordSample | FileSample] = [
        RecordSample(NOW - 60_000, item.reading, item.usage, item.usage)  # type: ignore[arg-type]
        for item in items
    ]
    later = ((NOW + H, entry("seat-a", used_percent=5)), (NOW + 5 * H, entry("seat-a", state="exhausted")))
    samples += [_file(NOW - H, NOW - H, 90, later), _file(NOW - H, None)]
    for sample in samples:
        made = steps.stretches(sample)
        starts = [summary.ms_of(start) for start in made["starts"]]
        assert starts[0] == sample.at
        assert starts == sorted(set(starts))
        marks = [mark for mark in summary.thresholds(sample) if mark > sample.at]
        for at in [sample.at, *marks, *(mark - 1 for mark in marks), *(mark + 1 for mark in marks)]:
            index = max(at_index for at_index, start in enumerate(starts) if start <= at)
            for fable, figures in ((False, made["general"]), (True, made["fable"])):
                assert figures[index] == summary.sample_free(sample, at, fable), (at, fable)


def test_the_collector_of_cycles_waits_while_a_summary_is_computed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The summary pauses the collector of cycles while it builds its samples (`collector.PAUSE`): paused during the
    computation, on again after it; an inner pause keeps it paused until the outer one ends; a pause the process had
    before stays; an error ends the pause as well."""
    seen: list[bool] = []
    real = summary._compute

    def watched(*args: Any) -> dict[str, Any]:
        seen.append(gc.isenabled())
        return real(*args)

    monkeypatch.setattr(summary, "_compute", watched)
    rows = [row("0193002d-0000-7000-8000-000000000001")]
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    query = summary.checked({}, now)
    assert gc.isenabled()
    summary.compute(summary.Inputs(rows), query, now)
    assert (seen, gc.isenabled()) == ([False], True)
    pause = collector.CollectorPause()
    with pause:
        with pause:
            assert not gc.isenabled()
        assert not gc.isenabled()  # the outer pause still holds
    assert gc.isenabled()
    gc.disable()
    try:
        summary.compute(summary.Inputs(rows), query, now)
        assert not gc.isenabled()  # the process's own pause stays
    finally:
        gc.enable()
    with pytest.raises(ZeroDivisionError), pause:
        _ = 1 / 0
    assert gc.isenabled()


def test_windows_out_of_order_are_ordered_as_before() -> None:
    """A reading whose windows come out of order is ordered (`_windows`), and so are counted windows given out of
    order (`counted_windows`): the shortcut for ordered windows changes no list."""
    stored = [
        {"window": "weekly:Fable", "used_percent": 10, "resets_at": None},
        {"window": "seven_day", "used_percent": 20, "resets_at": None},
        {"window": "five_hour", "used_percent": 30, "resets_at": None},
    ]
    found = summary._windows(stored)
    assert [window.window for window in found] == ["five_hour", "seven_day", "weekly:Fable"]
    assert summary.counted_windows(list(reversed(found))) == found
    assert summary.counted_windows(found) == found


def test_a_token_file_stored_without_a_fable_part_counts_without_one() -> None:
    """A sample an older hub stored has no Fable part (`fable_floor` leaves it as it is): no state and no window for
    Fable, as the page counted it, never an error."""
    old = {key: value for key, value in entry("seat-a").items() if key != "fable"}
    found = summary.file_row(old)
    assert (found.fable_usage, found.fable_windows, found.usage.state) == (None, (), "usable")  # type: ignore[union-attr]
    sample = FileSample(NOW - 60_000, history.fable_floor(old), ())
    charts = _course({}, {"seat-a": sample}, [found], _span(NOW - 15 * 60_000, NOW))
    assert charts[False]["lines"][0]["values"] == [60.0]
    # with the switch "Fable" it has no figure: no state for Fable
    assert charts[True]["lines"][0]["values"] == [None]


def test_the_samples_of_the_hub_as_the_steps_read_them() -> None:
    reading = {"fetched_at": "2026-11-21T11:00:00.000Z", "unreadable": False, "windows": []}
    state = {"usable": False, "binding": "weekly:Fable", "release": None}
    at = summary.ms_text("2026-11-21T11:00:00.000Z")
    record = summary.record_sample(at, reading, state, state)
    assert (record.at, record.reading.at) == (at, at)
    assert record.usage.binding is None
    assert record.fable_usage.binding == "weekly:Fable"
    # a token file's later entries come in the order of their times
    later = [
        {"from": "2026-11-21T11:55:00.000Z", "entry": entry("seat-a")},
        {"from": "2026-11-21T11:50:00.000Z", "entry": entry("seat-a")},
    ]
    file = summary.file_sample_of(NOW - 20 * 60_000, {"entry": entry("seat-a"), "later": later})
    assert file.at == NOW - 20 * 60_000
    assert [start for start, _entry in file.later] == [NOW - 10 * 60_000, NOW - 5 * 60_000]
