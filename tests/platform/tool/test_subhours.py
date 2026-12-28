"""`subscriptions hours` against the hub double (SUB-HOURS): the span the web reads for a range - from the start of the
hour that holds now minus the range up to now, the hours beginning at the minute of the local zone or of `--minute` -,
the hub's hours with their total, and `response_invalid` for a malformed answer. For it and `subscriptions
workspace-hours`: the order that is followed until the figures are there (SUB-HOURS-ORDER) and the `note` of figures
that may miss hours (SUB-HOURS-PREPARED)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from agent_platform import subhours, subsummary

from .conftest import Tool
from .fakes.subscriptions import state_of
from .hubfake import HubFake, User

NOW = datetime(2026, 12, 2, 12, 7, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subhours, "now_ms", lambda: int(NOW.timestamp() * 1000))


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The local zone of the process: a test sets `TZ`; the zone of before comes back after it."""
    yield
    monkeypatch.undo()
    time.tzset()


def _local(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("TZ", name)
    time.tzset()


def test_the_span_of_a_range_and_the_hours_of_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    state = state_of(hub)
    state.hours = {
        "since": "2026-12-01T12:00:00.000Z",
        "until": "2026-12-02T12:07:30.000Z",
        "minute": 0,
        "hours": [
            {"start": "2026-12-01T12:00:00.000Z", "tokens": 1250},
            {"start": "2026-12-01T13:00:00.000Z", "tokens": 0},
            {"start": "2026-12-01T14:00:00.000Z", "tokens": 37},
        ],
        "lines": [
            {"category": "workspace", "provider": "claude", "tokens": [1000, 0, 0]},
            {"category": "workspace", "provider": "openai", "tokens": [200, 0, 30]},
            {"category": "view", "provider": "claude", "tokens": [0, 0, 0]},
            {"category": "view", "provider": "openai", "tokens": [0, 0, 0]},
            {"category": "other", "provider": "claude", "tokens": [50, 0, 0]},
            {"category": "other", "provider": "openai", "tokens": [0, 0, 7]},
        ],
    }
    code, found = tool.run("subscriptions", "hours", "--minute", "0")
    assert code == 0
    assert state.hours_queries[-1] == {
        "since": "2026-12-01T12:00:00.000Z",
        "until": "2026-12-02T12:07:30.000Z",
        "minute": "0",
    }
    assert found == {
        "ok": True,
        "range": "24h",
        "since": "2026-12-01T12:00:00.000Z",
        "until": "2026-12-02T12:07:30.000Z",
        "minute": 0,
        "total": 1287,
        "hours": state.hours["hours"],
        "lines": [
            {"category": "workspace", "provider": "claude", "total": 1000, "tokens": [1000, 0, 0]},
            {"category": "workspace", "provider": "openai", "total": 230, "tokens": [200, 0, 30]},
            {"category": "view", "provider": "claude", "total": 0, "tokens": [0, 0, 0]},
            {"category": "view", "provider": "openai", "total": 0, "tokens": [0, 0, 0]},
            {"category": "other", "provider": "claude", "total": 50, "tokens": [50, 0, 0]},
            {"category": "other", "provider": "openai", "total": 7, "tokens": [0, 0, 7]},
        ],
    }
    assert sum(line["total"] for line in found["lines"]) == found["total"]
    # another range, hours beginning at half past (a zone at UTC+05:30)
    state.hours = None
    found = tool.run("subscriptions", "hours", "--range", "7d", "--minute", "30")[1]
    assert state.hours_queries[-1]["since"] == "2026-11-25T11:30:00.000Z"
    assert (found["minute"], found["total"], found["hours"], found["lines"]) == (
        30,
        0,
        [{"start": "2026-11-25T11:30:00.000Z", "tokens": 0}],
        [],
    )
    # a hub from before SUB-HOURS-PROVIDER names one provider on every line: given as sent, the sums are right
    lines = [{"category": "workspace", "provider": "claude", "tokens": [3]}]
    state.hours = {**SPAN, "hours": [{"start": "2026-12-01T12:00:00.000Z", "tokens": 3}], "lines": lines}
    found = tool.run("subscriptions", "hours", "--minute", "0")[1]
    assert (found["total"], found["lines"]) == (3, [{**lines[0], "total": 3}])
    # an older hub sends no lines
    state.hours = {**SPAN, "hours": [{"start": "2026-12-01T12:00:00.000Z", "tokens": 3}]}
    found = tool.run("subscriptions", "hours", "--minute", "0")[1]
    assert (found["total"], found["lines"]) == (3, [])
    assert tool.run("subscriptions", "hours", "--range", "1y")[1]["reason"] == "range"
    assert tool.run("subscriptions", "hours", "--minute", "7")[1]["reason"] == "minute"
    assert tool.run("subscriptions", "hours", "--minute", "60")[1]["reason"] == "minute"


COMMANDS = [("hours",), ("workspace-hours", "--org", "0190f000-0000-7000-8000-0000000000a1")]


def _figures(hub: HubFake) -> None:
    """Figures for both commands."""
    state = state_of(hub)
    state.hours = {**SPAN, "hours": [{"start": SPAN["since"], "tokens": 3}], "prepared": True}
    splits: dict[str, object] = {"people": [], "people_rest": None, "categories": [], "categories_rest": None}
    state.workspace_hours = {**state.hours, "total": 3, **splits}


@pytest.mark.parametrize("command", COMMANDS)
def test_the_figures_the_hub_makes_after_the_request(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    """SUB-HOURS-ORDER: the tool asks again for the same span with every answer's own order until the figures come."""
    pauses: list[float] = []
    monkeypatch.setattr(subsummary, "SLEEP", pauses.append)
    _figures(hub)
    state = state_of(hub)
    state.hours_orders = [{"id": "a" * 22, "state": "waiting"}, {"id": "b" * 22, "state": "working"}]
    code, found = tool.run("subscriptions", *command, "--minute", "0")
    assert (code, found["total"], "note" in found) == (0, 3, False)
    queries = state.hours_queries or [query for _org, query in state.workspace_queries]
    span = {"since": "2026-12-01T12:00:00.000Z", "until": "2026-12-02T12:07:30.000Z", "minute": "0"}
    assert queries == [span, {**span, "order": "a" * 22}, {**span, "order": "b" * 22}]
    assert pauses == list(subsummary.ORDER_PAUSES[:2])
    # figures that never come are an error with a text, never an answer without them
    monkeypatch.setattr(subsummary, "ORDER_ASKS", 3)
    state.hours_orders = [{"id": "a" * 22, "state": "waiting"}] * 4
    found = tool.run("subscriptions", *command, "--minute", "0")[1]
    assert (found["ok"], found["error"], found["reason"]) == (False, "hub_refused", "hours_waiting")
    for order in ("noise", {"state": "waiting"}):
        state.hours_orders = [order]
        assert tool.run("subscriptions", *command, "--minute", "0")[1]["reason"] == "response_invalid"


def test_slow_answers_end_the_wait_within_a_minute(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit is the time from the first request on, not the number of requests: here each step takes 500 ms more
    than its pause, as with an answer that slow."""
    now = [0.0]
    monkeypatch.setattr(subsummary, "ELAPSED", lambda: now[0])
    monkeypatch.setattr(subsummary, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds + 0.5))
    _figures(hub)
    state = state_of(hub)
    state.hours_orders = [{"id": "a" * 22, "state": "waiting"}] * (subsummary.ORDER_ASKS + 1)
    found = tool.run("subscriptions", "hours", "--minute", "0")[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "hours_waiting")
    assert 58 < now[0] <= subsummary.ORDER_SECONDS + 0.5
    assert len(state.hours_queries) < 65  # 121 without the limit of time


def test_a_pause_that_ends_after_the_minute_sends_nothing_more(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    monkeypatch.setattr(subsummary, "ELAPSED", lambda: now[0])
    monkeypatch.setattr(subsummary, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + 90.0))
    _figures(hub)
    state = state_of(hub)
    state.hours_orders = [{"id": "a" * 22, "state": "waiting"}] * 2
    found = tool.run("subscriptions", "hours", "--minute", "0")[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "hours_waiting")
    assert len(state.hours_queries) == 1


@pytest.mark.parametrize("command", COMMANDS)
def test_hours_the_hub_still_sums_are_named(tool: Tool, hub: HubFake, account: User, command: tuple[str, ...]) -> None:
    """SUB-HOURS-PREPARED: figures that may miss tokens say so; an older hub, whose figures miss none, names nothing."""
    _figures(hub)
    state = state_of(hub)
    for prepared, note in ((True, None), (False, subhours.UNPREPARED), (None, "response_invalid")):
        state.hours["prepared"] = state.workspace_hours["prepared"] = prepared
        found = tool.run("subscriptions", *command, "--minute", "0")[1]
        assert found.get("note", found.get("reason")) == note
    del state.hours["prepared"], state.workspace_hours["prepared"]
    assert "note" not in tool.run("subscriptions", *command, "--minute", "0")[1]


@pytest.mark.usefixtures("zone")
def test_the_hours_of_the_local_zone(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    state = state_of(hub)
    now = int(NOW.timestamp() * 1000)
    for name, minute in (("UTC", 0), ("Asia/Kolkata", 30), ("Asia/Kathmandu", 15), ("America/St_Johns", 30)):
        _local(monkeypatch, name)
        assert subhours.local_minute(now) == minute, name
    _local(monkeypatch, "Asia/Kolkata")
    assert tool.run("subscriptions", "hours", "--range", "1h")[1]["minute"] == 30
    assert state.hours_queries[-1] == {
        "since": "2026-12-02T10:30:00.000Z",
        "until": "2026-12-02T12:07:30.000Z",
        "minute": "30",
    }


def test_the_start_of_an_hour() -> None:
    at = int(datetime(2026, 12, 2, 13, 37, tzinfo=UTC).timestamp() * 1000)
    assert subhours.hour_start(at, 0) == int(datetime(2026, 12, 2, 13, tzinfo=UTC).timestamp() * 1000)
    assert subhours.hour_start(at, 45) == int(datetime(2026, 12, 2, 12, 45, tzinfo=UTC).timestamp() * 1000)


SPAN = {"since": "2026-12-01T12:00:00.000Z", "until": "2026-12-01T13:00:00.000Z"}


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {**SPAN, "hours": "noise"},
        {"since": "2026-12-01T12:00:00.000Z", "hours": []},
        {"until": "2026-12-01T12:00:00.000Z", "hours": []},
        {**SPAN, "hours": ["noise"]},
        {**SPAN, "hours": [{"start": "noon", "tokens": 1}]},
        {**SPAN, "hours": [{"start": "2026-12-01T12:00:00.000Z", "tokens": True}]},
        {**SPAN, "hours": [{"start": "2026-12-01T12:00:00.000Z", "tokens": 1.5}]},
        {**SPAN, "hours": [{"start": "2026-12-01T12:00:00.000Z", "tokens": -1}]},
        {**SPAN, "hours": [], "lines": "noise"},
        {**SPAN, "hours": [], "lines": ["noise"]},
        {**SPAN, "hours": [], "lines": [{"category": "pool", "provider": "claude", "tokens": []}]},
        {**SPAN, "hours": [], "lines": [{"category": "workspace", "provider": 1, "tokens": []}]},
        {**SPAN, "hours": [], "lines": [{"category": "workspace", "provider": "claude", "tokens": "noise"}]},
        {**SPAN, "hours": [], "lines": [{"category": "workspace", "provider": "claude", "tokens": [1]}]},
        {
            **SPAN,
            "hours": [{"start": "2026-12-01T12:00:00.000Z", "tokens": 1}],
            "lines": [{"category": "view", "provider": "claude", "tokens": [-1]}],
        },
    ],
)
def test_a_malformed_answer_is_refused(tool: Tool, hub: HubFake, account: User, answer: dict[str, object]) -> None:
    state_of(hub).hours = answer
    assert tool.run("subscriptions", "hours", "--minute", "0")[1]["reason"] == "response_invalid"
