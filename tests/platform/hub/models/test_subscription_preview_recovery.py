"""U-HUB-subscriptions (summary, SUB-SUMMARY, ADR-091 section 3d as of 2026-12-12): the preview of "net free over time"
recovers to the value every subscription has once all its windows reset.

The owner's report of 2026-12-12 (page "My subscriptions", 30 days, preview on): the line of "DFX Workspace" stood at
4.8 %, 40 of 74 usable, the next release in 2 minutes; its preview rose over about four days and then stayed at about
92 %, never 100 %, while the line "View only" reached 100 % within two days. Without further use every 5-hour and weekly
window resets within at most 7 days, so the line must reach 100 % - apart from the subscriptions that cannot recover
without an action (refused by the provider, or not usable without any known end), which the hub names per line
(`held`) and leaves out of the line after now.

`case()` builds that page from fixed fixtures: 74 subscriptions of "DFX Workspace" - usable ones with 5-hour and weekly
windows, ones whose reset passed already, one without a reset, weeks per model (Fable, Opus), used-up ones with a
release, ones the provider refused, one limited without an end, a token file whose release passed, unmeasured and
unreadable ones - and 10 of "View only". Each fixture states from first principles how its figure develops (`Expect`);
the preview of the hub must equal the mean of those figures at every point, for the 7 days of the milestones, the chart
of 24 hours and of 30 days, with the switch "Fable" off and on. The rules one by one are in
`test_subscription_summary_rules.py`."""

from __future__ import annotations

import dataclasses
import itertools
from dataclasses import dataclass
from typing import Any

import pytest

from agent_hub.crypto.encoding import parse_time
from agent_hub.subscriptions import summary
from agent_hub.subscriptions.summary import VERIFIED, VIEW, WORKSPACE, Reading, Row, Usage, Window

NOW = summary.ms_of(parse_time("2026-12-12T10:48:00.000Z"))
MINUTE = 60_000
H = 60 * MINUTE
D = 24 * H
LINES = [(WORKSPACE, "claude"), (VIEW, "claude")]
WORKSPACE_LINE = 0
ID_DEFERRED = "0193002d-0000-7000-8000-0000000000d1"


Planned = tuple[tuple[str, float, int], ...]
"""The windows of a plan: `(window, used, resets)`."""
Plan = tuple[int | None, Planned] | None
"""How one subscription's figure develops (`Expect`)."""


@dataclass(frozen=True)
class Expect:
    """How one subscription's figure develops after now from first principles, per variant (`False`: the switch
    "Fable" off): `None` it is left out of its line, else `(free_from, windows)` - 0 % before `free_from` (None: usable
    now), from then on the product of what is left of `windows`, each `(used, resets)` fully free from `resets` on, the
    week and the week of Fable one period (the tighter binds)."""

    general: Plan
    fable: Plan


def figure(expected: Plan, at: int) -> float | None:
    if expected is None:
        return None
    free_from, windows = expected
    if free_from is not None and at < free_from:
        return 0.0
    frees = {name: 100.0 if at >= resets else max(0.0, 100.0 - used) for name, used, resets in windows}
    if not frees:
        return None
    five = frees.pop("five_hour", None)
    # the week, the week of Fable (a cap inside the week) or a token file's fullest window: the tightest binds
    week = min(frees.values()) if frees else None
    product = 100.0
    for free in (five, week):
        if free is not None:
            product = product * free / 100
    return product


def record(
    key: str,
    windows: tuple[Window, ...],
    *,
    state: str = "usable",
    release: int | None = None,
    read: int = NOW - 10 * MINUTE,
    category: str = WORKSPACE,
    fable: Usage | None = None,
    blocked: bool = False,
    measured: bool = True,
    unreadable: bool = False,
) -> Row:
    usage = Usage(state, None, release)
    return Row(
        key=key,
        source="record",
        category=category,
        verdict=VERIFIED,
        reading=Reading(read, unreadable, windows) if measured else None,
        usage=usage,
        fable_usage=fable or usage,
        fable_windows=None,
        name=None,
        entry=None,
        blocked=blocked,
    )


def file_entry(label: str, state: str, used: float, resets: int, **fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "label": label,
        "state": state,
        "readable": True,
        "used_percent": used,
        "resets_at": summary.when(resets),
        "limited_at": None,
        "until": None,
        "fetched_at": summary.when(NOW - 2 * H),
        "fable": {"used_percent": used, "resets_at": summary.when(resets), "release": None},
    }
    found.update(fields)
    return found


Case = list[tuple[Row, Expect]]


def case() -> Case:
    """The page of the owner's report (module docstring), in the order the hub lists it."""
    found: Case = []

    def add(row: Row, general: Plan, fable: Plan | str = "same") -> None:
        found.append((row, Expect(general, general if isinstance(fable, str) else fable)))

    def planned(windows: tuple[Window, ...]) -> Planned:
        """The windows as a plan; each names its reset here."""
        return tuple((window.window, window.used, window.resets or 0) for window in windows)

    # 32 usable with a 5-hour and a weekly window, the weeks resetting over the next four days
    windows: tuple[Window, ...]
    for index in range(32):
        windows = (
            Window("five_hour", (index * 7) % 40, NOW + (5 + (index * 9) % 290) * MINUTE),
            Window("seven_day", 88 + index % 6, NOW + H + index * (4 * D - 2 * H) // 31),
        )
        if index < 2:
            # the week of Fable used up without a known reset: for Fable used up for an unknown time - it resets at the
            # latest a week after the reading that measured it
            read = NOW - 3 * D
            fable_usage = Usage("exhausted", "weekly:Fable", None)
            row = record(f"a{index:02d}", (*windows, Window("weekly:Fable", 100, None)), read=read, fable=fable_usage)
            latest = read + 7 * D
            add(row, (None, planned(windows)), (latest, (*planned(windows), ("weekly:Fable", 100, latest))))
        else:
            add(record(f"a{index:02d}", windows), (None, planned(windows)))
    # 2 whose 5 hours reset before now (a reading of yesterday): the 5 hours are free again already
    for index in range(2):
        windows = (Window("five_hour", 80, NOW - 3 * H), Window("seven_day", 97, NOW + (30 + 20 * index) * H))
        add(record(f"s{index}", windows, read=NOW - D), (None, planned(windows)))
    # 1 whose week names no reset (the provider left it out): it resets at the latest a week after its reading
    read = NOW - 5 * D
    row = record("m0", (Window("five_hour", 0, None), Window("seven_day", 50, None)), read=read)
    add(row, (None, (("five_hour", 0, read + 5 * H), ("seven_day", 50, read + 7 * D))))
    # 5 with weeks per model: Opus used up limits only Opus (no factor), the week of Fable counts for Fable only
    for index in range(5):
        whole = (Window("five_hour", 10, NOW + 2 * H), Window("seven_day", 96, NOW + (10 + 12 * index) * H))
        fable_week = Window("weekly:Fable", 90, NOW + 3 * D)
        windows = (*whole, fable_week, Window("weekly:opus", 100, NOW + D))
        add(record(f"p{index}", windows), (None, planned(whole)), (None, planned((*whole, fable_week))))
    # 24 used up with a known release: the release in 2 minutes first, the others over the next four days
    for index in range(24):
        release = NOW + 2 * MINUTE + index * (4 * D - H) // 23
        if index == 0:
            # the 5 hours used up, the week not: 30 % left from the release until the week resets
            windows = (Window("five_hour", 100, release), Window("seven_day", 70, NOW + 2 * D))
        else:
            windows = (Window("five_hour", 40, NOW + 3 * H), Window("seven_day", 100, release))
        add(record(f"x{index:02d}", windows, state="exhausted", release=release), (release, planned(windows)))
    # 3 the provider refused ("needs action": a new login), read three days ago: never usable again by a reset
    for index in range(3):
        windows = (Window("five_hour", 0, NOW - 2 * D), Window("seven_day", 20, NOW - D))
        add(record(f"b{index}", windows, state="exhausted", blocked=True, read=NOW - 3 * D), None)
    # 1 limited without a known end and no window used up: nothing foreseeable ends it
    windows = (Window("five_hour", 20, NOW + H), Window("seven_day", 30, NOW + 2 * D))
    add(record("l0", windows, state="exhausted"), None)
    # 1 token file its device still calls used up although its release passed an hour ago
    passed = summary.file_row(file_entry("seat-passed", "exhausted", 100, NOW - H, until=summary.when(NOW - H)))
    add(passed, (NOW + summary.SETTLE_MS, ((summary.FULLEST, 100, NOW - H),)))
    # 3 not measured and 2 unreadable ("needs action": a login): in no figure, as on the page
    for index in range(3):
        add(record(f"u{index}", (), state="exhausted", measured=False), None)
    for index in range(2):
        add(record(f"r{index}", (), state="exhausted", unreadable=True), None)
    # 10 only to look at, back to 100 % within two days
    for index in range(10):
        windows = (Window("seven_day", 50, NOW + (4 + 4 * index) * H),)
        add(record(f"v{index}", windows, category=VIEW), (None, planned(windows)))
    return found


def rows_of(found: Case) -> list[Row]:
    return [row for row, _expect in found]


def expected_line(found: Case, category: str, at: int, fable: bool) -> float | None:
    figures = [
        figure(expect.fable if fable else expect.general, at) for row, expect in found if row.category == category
    ]
    counted = [value for value in figures if value is not None]
    return sum(counted) / len(counted) if counted else None


def test_the_case_is_the_page_of_the_report() -> None:
    rows = summary.for_fable(rows_of(case()), False)
    sections = summary.sections(rows, NOW)
    workspace = sections[0]
    assert (workspace["category"], workspace["counted"], workspace["usable"]) == (WORKSPACE, 74, 40)
    assert workspace["next_release"] == summary.when(NOW + 2 * MINUTE)
    assert workspace["headline"]["free_percent"] == pytest.approx(4.8, abs=0.05)
    assert workspace["headline"]["accounts"] == 69


@pytest.mark.parametrize("fable", [False, True])
@pytest.mark.parametrize("length", [summary.PREVIEW_MS, D, 30 * D])
def test_the_preview_is_the_mean_of_every_subscription_recovering(fable: bool, length: int) -> None:
    found = case()
    shown = summary.for_fable(rows_of(found), fable)
    preview = summary.preview(shown, LINES, NOW, length)
    x = [summary.ms_text(at) for at in preview["x"]]
    assert (x[0], x[-1]) == (NOW, NOW + length)
    totals = summary.line_totals(shown, NOW)
    for index, (category, provider) in enumerate(LINES):
        values = preview["lines"][index]["values"]
        # at now the figure the page shows, after it every point the mean of the figures from first principles
        assert values[0] == pytest.approx(totals[(category, provider)])
        for at, value in zip(x[1:], values[1:], strict=True):
            assert value == pytest.approx(expected_line(found, category, at, fable)), summary.when(at)
        # the line is constant between its points: half-way between two points it has the value of the earlier
        for start, stop, value in zip(x, x[1:], values, strict=False):
            if start > NOW:
                assert expected_line(found, category, (start + stop) // 2, fable) == pytest.approx(value)


@pytest.mark.parametrize("fable", [False, True])
def test_the_preview_reaches_100_percent_and_names_who_cannot_recover(fable: bool) -> None:
    shown = summary.for_fable(rows_of(case()), fable)
    week = summary.preview(shown, LINES, NOW)
    workspace, view = week["lines"]
    # 3 refused by the provider, 1 limited without an end: named apart with their keys in the order of the rows, out
    # of the line after now
    assert workspace["held"] == [
        {"reason": "blocked", "count": 3, "subscriptions": ["b0", "b1", "b2"]},
        {"reason": "unknown_release", "count": 1, "subscriptions": ["l0"]},
    ]
    assert view["held"] == []
    assert workspace["values"][-1] == pytest.approx(100.0)
    assert view["values"][-1] == pytest.approx(100.0)
    reached = {mark["mark"]: mark["at"] for mark in workspace["milestones"]}
    assert reached[100] is not None
    # without Fable every week resets within four days; for Fable the two weeks of Fable without a reset last until a
    # week after their reading (three days ago): four days
    assert summary.ms_text(reached[100]) <= NOW + 4 * D
    assert summary.ms_text(view["milestones"][2]["at"]) <= NOW + 2 * D


def test_24_hours_and_30_days_end_at_the_value_then() -> None:
    found = case()
    rows = summary.for_fable(rows_of(found), False)
    day = summary.preview(rows, LINES, NOW, D)["lines"][WORKSPACE_LINE]["values"]
    month = summary.preview(rows, LINES, NOW, 30 * D)["lines"][WORKSPACE_LINE]["values"]
    assert day[0] == pytest.approx(4.8, abs=0.05)
    assert day[-1] == pytest.approx(expected_line(found, WORKSPACE, NOW + D, False))
    assert 20 < day[-1] < 40
    assert month[-1] == pytest.approx(100.0)
    # monotone: without further use nothing gets less free
    for values in (day, month):
        assert all(later >= earlier - 1e-9 for earlier, later in itertools.pairwise(values[1:]))


def test_the_page_figure_at_now_is_kept_in_both_variants() -> None:
    rows = rows_of(case())
    for fable in (False, True):
        shown = summary.for_fable(rows, fable)
        assert summary.preview(shown, LINES, NOW)["lines"][WORKSPACE_LINE]["values"][0] == pytest.approx(
            summary.line_totals(shown, NOW)[(WORKSPACE, "claude")]
        )


def _single(row: Row, at: int) -> float | None:
    """The figure of one subscription in its line at `at`: at now the page's (`_part`), after it by its outlook."""
    return summary._part(row, NOW)[1] if at <= NOW else summary.outlook_figure(summary.outlook(row, NOW), at)


def _course(row: Row) -> tuple[list[int], list[float | None]]:
    """The points of the 7-day preview of a line that holds `row` alone, and its values."""
    found = summary.preview([row], LINES[:1] if row.category == WORKSPACE else LINES[1:], NOW)
    return [summary.ms_text(at) for at in found["x"]], found["lines"][0]["values"]


def test_a_5_hour_window_without_a_reset_resets_at_the_latest_5_hours_after_its_reading() -> None:
    row = record("f5", (Window("five_hour", 50, None),), read=NOW - H)
    found = summary.outlook(row, NOW)
    assert found == summary.Outlook(None, None, (Window("five_hour", 50, NOW + 4 * H),))
    assert _course(row) == ([NOW, NOW + 4 * H, NOW + summary.PREVIEW_MS], [50.0, 100.0, 100.0])


@pytest.mark.parametrize("ago", [6 * H, 5 * H], ids=["passed", "exactly-now"])
def test_a_window_without_a_reset_whose_latest_reset_passed_is_free_again_just_after_now(ago: int) -> None:
    """Read 6 hours ago (or exactly 5), its 5 hours have reset by now at the latest: the page still shows the reading
    (50 %), the preview 100 % just after now - never at now itself, which is the page's point."""
    row = record("f6", (Window("five_hour", 50, None),), read=NOW - ago)
    assert summary.outlook(row, NOW) == summary.Outlook(None, None, (Window("five_hour", 50, NOW + summary.SETTLE_MS),))
    assert _course(row) == ([NOW, NOW + summary.SETTLE_MS, NOW + summary.PREVIEW_MS], [50.0, 100.0, 100.0])


@pytest.mark.parametrize(
    "entry",
    [
        file_entry("seat-ignored", "ignored", 30, NOW + 2 * H),
        file_entry("seat-deferred-open", "deferred", 30, NOW + 2 * H),
    ],
    ids=["ignored", "deferred-without-end"],
)
def test_a_token_file_in_another_state_without_an_end_is_held_without_a_known_end(entry: dict[str, Any]) -> None:
    """A readable token file whose state is neither usable nor used up (`ignored`, or `deferred` without an end): the
    page counts it 0 %, and nothing foreseeable ends that state - held (`unknown_release`), never refused (`blocked`)
    and never recovering by its window's reset."""
    row = summary.file_row(entry)
    assert row.usage is not None
    assert (row.usage.state, row.blocked, row.deferred_until) == ("other", False, None)
    assert summary.outlook(row, NOW) == summary.Outlook(
        summary.HELD_UNKNOWN, None, (Window(summary.FULLEST, 30, NOW + 2 * H),)
    )
    line = summary.preview([row], LINES[:1], NOW)["lines"][0]
    assert line["held"] == [{"reason": "unknown_release", "count": 1, "subscriptions": [row.key]}]
    assert _course(row) == ([NOW, NOW + 1, NOW + summary.PREVIEW_MS], [0.0, None, None])


def test_a_used_up_week_per_model_holds_nothing_of_the_whole_subscription() -> None:
    """Used up without a release, its only window at 100 % a week per model (no counted window, ADR-081 section 2):
    that week limits its model only, so it does not end what holds the subscription - held (`unknown_release`), not
    released at the week's reset."""
    row = record("w0", (Window("seven_day", 30, NOW + D), Window("weekly:opus", 100, NOW + 2 * D)), state="exhausted")
    found = summary.outlook(row, NOW)
    assert found is not None
    assert (found.held, found.release, found.windows) == (
        summary.HELD_UNKNOWN,
        None,
        (Window("seven_day", 30, NOW + D),),
    )
    held = summary.preview([row], LINES[:1], NOW)["lines"][0]["held"]
    assert held == [{"reason": "unknown_release", "count": 1, "subscriptions": ["w0"]}]


@pytest.mark.parametrize("days", [30, 90])
def test_a_chart_preview_longer_than_7_days_keeps_its_steps_after_day_7(days: int) -> None:
    """The chart's preview of 30 or 90 days (`ahead`) counts every moment up to its end, not only the 7 days of the
    milestones: a reset after 10 days and a release after 12 days are its steps."""
    usable = record("l10", (Window("seven_day", 50, NOW + 10 * D),))
    used_up = record("l12", (Window("seven_day", 100, NOW + 12 * D),), state="exhausted", release=NOW + 12 * D)
    length = days * D
    found = summary.preview([usable, used_up], LINES[:1], NOW, length)
    assert [summary.ms_text(at) for at in found["x"]] == [NOW, NOW + 10 * D, NOW + 12 * D, NOW + length]
    assert found["lines"][0]["values"] == [25.0, 50.0, 100.0, 100.0]
    # the caller of the chart's preview passes the chart's range (`variant`'s `ahead`); the milestones keep 7 days
    shown = summary.variant([usable, used_up], False, NOW, None, length)
    assert shown["ahead"] == found
    assert shown["preview"]["x"] == [summary.when(NOW), summary.when(NOW + summary.PREVIEW_MS)]
    assert shown["preview"]["lines"][0]["values"] == [25.0, 25.0]


def test_the_moments_of_a_subscription_lie_in_now_exclusive_to_the_end_inclusive() -> None:
    """`outlook_moments` names the moments in `(now, now + length]`: a reset exactly at now is no moment (the point at
    now is the page's figure, which already counts it free), a reset exactly at the end is one."""
    row = record("m1", (Window("five_hour", 40, NOW), Window("seven_day", 60, NOW + D)))
    assert summary.moments_of(row, NOW, D) == {NOW + D}
    assert summary.changes([row], NOW, D) == [NOW + D]
    assert summary.moments_of(row, NOW, D - 1) == set()
    x, values = _course(row)
    assert (x, values) == ([NOW, NOW + D, NOW + summary.PREVIEW_MS], [40.0, 100.0, 100.0])


@pytest.mark.parametrize("ended", [NOW - MINUTE, NOW], ids=["passed", "exactly-now"])
def test_a_deferral_that_already_ended_counts_just_after_now(ended: int) -> None:
    row = summary.file_row(file_entry("seat-late", "deferred", 30, NOW + 2 * H, until=summary.when(ended)))
    assert summary.outlook(row, NOW) == summary.Outlook(
        None, NOW + summary.SETTLE_MS, (Window(summary.FULLEST, 30, NOW + 2 * H),)
    )
    assert _course(row) == (
        [NOW, NOW + summary.SETTLE_MS, NOW + 2 * H, NOW + summary.PREVIEW_MS],
        [0.0, pytest.approx(70.0), 100.0, 100.0],
    )


@pytest.mark.parametrize("reset", [NOW - H, NOW], ids=["passed", "exactly-now"])
def test_a_used_up_subscription_whose_used_up_window_already_reset_is_held_without_a_known_end(reset: int) -> None:
    """Used up without a release, and its only window at 100 % has reset already (or resets exactly at now, where
    `free_percent` counts it free): that window does not hold it, so nothing foreseeable ends what does - held
    (`unknown_release`), as the rule of `outlook` says; it counts at now (0 %) and leaves the line just after it."""
    row = record("r0", (Window("seven_day", 100, reset),), state="exhausted")
    found = summary.outlook(row, NOW)
    assert found is not None
    assert (found.held, found.release) == (summary.HELD_UNKNOWN, None)
    line = summary.preview([row], LINES[:1], NOW)["lines"][0]
    assert line["held"] == [{"reason": "unknown_release", "count": 1, "subscriptions": ["r0"]}]
    assert _course(row) == ([NOW, NOW + summary.SETTLE_MS, NOW + summary.PREVIEW_MS], [0.0, None, None])


def test_a_used_up_subscription_without_a_release_waits_for_the_last_of_its_used_up_windows() -> None:
    row = record("r1", (Window("five_hour", 100, NOW + H), Window("seven_day", 100, NOW + 2 * D)), state="exhausted")
    found = summary.outlook(row, NOW)
    assert found is not None
    assert (found.held, found.release) == (None, NOW + 2 * D)
    assert _course(row) == ([NOW, NOW + 2 * D, NOW + summary.PREVIEW_MS], [0.0, 100.0, 100.0])


def test_a_token_file_the_hub_defers_is_usable_again_when_the_deferral_ends() -> None:
    until = NOW + 4 * MINUTE
    row = summary.file_row(file_entry("seat-deferred", "deferred", 30, NOW + 2 * H, until=summary.when(until)))
    assert _single(row, NOW) == 0.0
    assert _single(row, until - 1) == 0.0
    assert _single(row, until) == pytest.approx(70.0)
    assert _single(row, NOW + 2 * H) == pytest.approx(100.0)
    assert summary.moments_of(row, NOW) == {until, NOW + 2 * H}
    # blocked: refused, a new reading is needed - named apart
    blocked = summary.file_row(file_entry("seat-blocked", "blocked", 30, NOW + 2 * H))
    assert summary.outlook(blocked, NOW) == summary.Outlook(
        summary.HELD_BLOCKED, None, (Window(summary.FULLEST, 30, NOW + 2 * H),)
    )


def _named_like(entry: dict[str, Any], *, blocked: bool = False) -> Row:
    """A record without a reading of its own named like the token file of `entry` (`blocked`: the hub blocks the record
    itself), as `subscription_rows` lists it."""
    unread = record(ID_DEFERRED, (), measured=False, blocked=blocked)
    named = dataclasses.replace(unread, name=summary.name_key(entry["label"]), usage=None, fable_usage=None)
    [row] = summary.subscription_rows([named], [entry])
    assert (row.key, row.source, row.name, row.entry) == (ID_DEFERRED, "record", named.name, None)
    return row


@pytest.mark.parametrize(
    "entry",
    [
        file_entry("seat-deferred", "deferred", 30, NOW + 2 * H, until=summary.when(NOW + 4 * MINUTE)),
        file_entry("seat-blocked", "blocked", 30, NOW + 2 * H),
        file_entry("seat-used", "exhausted", 100, NOW + 3 * D, until=summary.when(NOW + D)),
        file_entry("seat-usable", "usable", 40, NOW + 2 * H),
    ],
    ids=lambda entry: entry["state"],
)
def test_a_record_named_like_a_token_file_takes_every_field_the_file_has_from_its_entry(entry: dict[str, Any]) -> None:
    """Every field of the file's row from its entry is the record's too (a field added later and not taken over by
    `subscription_rows` fails here); the record keeps its own key, source, category, verdict, name and no entry."""
    row, file = _named_like(entry), summary.file_row(entry)
    for field in dataclasses.fields(Row):
        if field.name not in ("key", "source", "category", "verdict", "name", "entry"):
            assert getattr(row, field.name) == getattr(file, field.name), field.name


@pytest.mark.parametrize("fable", [False, True])
def test_a_record_named_like_a_refused_token_file_is_held(fable: bool) -> None:
    """A token file in the state `blocked` (its device's read was refused): the record named like it is refused too."""
    row = _named_like(file_entry("seat-blocked", "blocked", 30, NOW + 2 * H))
    assert row.blocked
    found = summary.outlook(summary.for_fable([row], fable)[0], NOW)
    assert found is not None
    assert found.held == summary.HELD_BLOCKED


@pytest.mark.parametrize("fable", [False, True])
@pytest.mark.parametrize(
    "entry",
    [
        file_entry("seat-usable", "usable", 40, NOW + 2 * H),
        file_entry("seat-used", "exhausted", 100, NOW + 3 * D, until=summary.when(NOW + D)),
    ],
    ids=lambda entry: entry["state"],
)
def test_a_refused_record_named_like_a_token_file_that_is_not_refused_stays_held(
    entry: dict[str, Any], fable: bool
) -> None:
    """The hub's own block of the record (`Row.blocked` from `hub.access_limit`) stays when the record takes the reading
    and the state of a token file that is not refused (the other half of `subscription_rows`' rule) - also when the
    file is usable: the block counts before the state (`outlook`)."""
    row = _named_like(entry, blocked=True)
    assert row.blocked
    assert row.usage is not None
    assert row.usage.state == entry["state"]
    shown = summary.for_fable([row], fable)
    found = summary.outlook(shown[0], NOW)
    assert found is not None
    assert found.held == summary.HELD_BLOCKED
    held = summary.preview(shown, LINES[:1], NOW)["lines"][0]["held"]
    assert held == [{"reason": "blocked", "count": 1, "subscriptions": [ID_DEFERRED]}]
    # without the block it recovers
    unblocked = summary.outlook(summary.for_fable([_named_like(entry)], fable)[0], NOW)
    assert unblocked is not None
    assert unblocked.held is None


@pytest.mark.parametrize("fable", [False, True])
def test_a_record_named_like_a_deferred_token_file_recovers_when_the_deferral_ends(fable: bool) -> None:
    """A record without a reading of its own takes the reading, the states and the deferral of the token file named
    like it (`subscription_rows`) - never the file's entry, which the answer shows for a token file only."""
    until = NOW + 4 * MINUTE
    entry = file_entry("seat-deferred", "deferred", 30, NOW + 2 * H, until=summary.when(until))
    row = _named_like(entry)
    shown = summary.for_fable([row], fable)
    assert summary.outlook(shown[0], NOW) == summary.Outlook(None, until, (Window(summary.FULLEST, 30, NOW + 2 * H),))
    found = summary.preview(shown, LINES[:1], NOW)
    line = found["lines"][0]
    assert [summary.ms_text(at) for at in found["x"]] == [NOW, until, NOW + 2 * H, NOW + summary.PREVIEW_MS]
    assert line["values"] == [0.0, pytest.approx(70.0), 100.0, 100.0]
    assert line["held"] == []


def test_a_used_up_token_file_without_a_release_recovers_at_the_reset_of_its_window() -> None:
    row = summary.file_row(file_entry("seat-unknown", "exhausted", 100, NOW + 3 * D))
    assert row.usage == Usage("exhausted", summary.FULLEST, None)
    assert _single(row, NOW + 3 * D - 1) == 0.0
    assert _single(row, NOW + 3 * D) == pytest.approx(100.0)


def test_a_used_up_subscription_without_a_counted_window_leaves_the_line_at_its_release() -> None:
    row = record("o0", (Window("weekly:opus", 100, NOW + D),), state="exhausted", release=NOW + D)
    assert _single(row, NOW) == 0.0
    assert _single(row, NOW + D - 1) == 0.0
    # usable then without a counted window: no figure, as the page counts it
    assert _single(row, NOW + D) is None
