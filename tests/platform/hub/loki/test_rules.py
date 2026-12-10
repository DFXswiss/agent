"""U-HUB-loki (ADR-775 sections 2 and 4): the hub's own checks of a query's parameters, the shape of the result it
relays and its settings of the log store login."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.config import ConfigError, LokiLogin, load_config
from agent_hub.loki import answer, params
from agent_hub.loki.client import Answer, TooLarge
from tests.platform.hub.conftest import hub_environ

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
LOGQL = '{app="api"}'


def text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def invalid(found: Any) -> list[str]:
    with pytest.raises(params.Invalid) as error:
        params.parse(found, NOW)
    return error.value.names


def test_the_defaults_and_the_request() -> None:
    query = params.parse({"query": LOGQL}, NOW)
    assert (query.start, query.end, query.limit, query.direction, query.step) == (
        NOW - timedelta(minutes=60),
        NOW,
        100,
        "backward",
        None,
    )
    assert query.seconds() == 3600
    sent = params.parse({"query": LOGQL, "since_minutes": 1, "step": 30, "limit": 1000}, NOW).request()
    assert sent == {
        "query": LOGQL,
        "start": str(int((NOW - timedelta(minutes=1)).timestamp()) * 10**9),
        "end": str(int(NOW.timestamp()) * 10**9),
        "limit": "1000",
        "direction": "backward",
        "step": "30",
    }


def test_a_range() -> None:
    start, end = NOW - timedelta(days=29, hours=1), NOW - timedelta(days=29)
    query = params.parse({"query": LOGQL, "start": text(start), "end": text(end), "direction": "forward"}, NOW)
    assert (query.start, query.end, query.direction, query.seconds()) == (start, end, "forward", 3600)
    tiny = params.parse({"query": LOGQL, "start": text(NOW - timedelta(milliseconds=1)), "end": text(NOW)}, NOW)
    assert tiny.seconds() == 1


@pytest.mark.parametrize(
    ("found", "names"),
    [
        ([], [""]),
        ({}, ["query"]),
        ({"query": ""}, ["query"]),
        ({"query": "x" * 2049}, ["query"]),
        ({"query": "a\nb"}, ["query"]),
        ({"query": LOGQL, "tail": True}, ["tail"]),
        ({"query": LOGQL, "since_minutes": 0}, ["since_minutes"]),
        ({"query": LOGQL, "since_minutes": True}, ["since_minutes"]),
        ({"query": LOGQL, "limit": 1001}, ["limit"]),
        ({"query": LOGQL, "step": 3601}, ["step"]),
        ({"query": LOGQL, "direction": "up"}, ["direction"]),
        ({"query": LOGQL, "start": "2026-12-07", "end": text(NOW)}, ["start"]),
        ({"query": LOGQL, "start": text(NOW), "end": "2026-02-31T00:00:00.000Z"}, ["end"]),
        ({"query": LOGQL, "start": 5, "end": text(NOW)}, ["start"]),
    ],
)
def test_fields_that_break_their_own_rule(found: Any, names: list[str]) -> None:
    assert invalid(found) == names


@pytest.mark.parametrize(
    ("found", "names"),
    [
        ({"query": LOGQL, "since_minutes": 5, "end": text(NOW)}, ["since_minutes", "end"]),
        ({"query": LOGQL, "start": text(NOW)}, ["start", "end"]),
        ({"query": LOGQL, "end": text(NOW)}, ["start", "end"]),
        # `end` after `start` and the span: the period of the hub's analysis reads (it names `since`, the start)
        ({"query": LOGQL, "start": text(NOW), "end": text(NOW)}, ["start"]),
        ({"query": LOGQL, "start": text(NOW - timedelta(hours=25)), "end": text(NOW)}, ["start"]),
        ({"query": LOGQL, "start": text(NOW), "end": text(NOW + timedelta(seconds=61))}, ["end"]),
        (
            {"query": LOGQL, "start": text(NOW - timedelta(days=30, minutes=1)), "end": text(NOW - timedelta(days=30))},
            ["start"],
        ),
    ],
)
def test_fields_that_break_a_rule_together(found: Any, names: list[str]) -> None:
    assert invalid(found) == names


def shaped(result_type: str, result: list[Any], **fields: Any) -> dict[str, Any]:
    return answer.shape(Answer(result_type, result), params.parse({"query": LOGQL, **fields}, NOW))


def test_streams_are_merged_ordered_limited_and_cut() -> None:
    result = [
        {"stream": {"app": "a"}, "values": [["3", "x" * 2500], ["1", "one"]]},
        {"stream": {"app": "b"}, "values": [["2", "two"]]},
    ]
    found = shaped("streams", result, direction="forward", limit=2)
    assert found == {
        "result_type": "streams",
        "entries": [
            {"ts": "1", "labels": {"app": "a"}, "line": "one"},
            {"ts": "2", "labels": {"app": "b"}, "line": "two"},
        ],
        "series": [],
        "rows_total": 3,
        "truncated": True,
    }
    assert len(shaped("streams", result)["entries"][0]["line"]) == answer.MAX_LINE


def test_the_answer_stays_within_its_bytes() -> None:
    result = [{"stream": {"app": "a"}, "values": [[str(n), "y" * 2000] for n in range(150)]}]
    found = shaped("streams", result, limit=1000)
    assert (found["rows_total"], found["truncated"]) == (150, True)
    assert 0 < len(found["entries"]) < 150


def test_metric_series() -> None:
    matrix = shaped("matrix", [{"metric": {"app": "a"}, "values": [[1764670000, "1"], [1764670060.5, "2"]]}])
    assert matrix["series"] == [{"labels": {"app": "a"}, "values": [[1764670000, "1"], [1764670060.5, "2"]]}]
    vector = shaped("vector", [{"metric": {}, "value": [1764670000, "3"]}])
    assert (vector["series"], vector["rows_total"], vector["truncated"]) == (
        [{"labels": {}, "values": [[1764670000, "3"]]}],
        1,
        False,
    )


@pytest.mark.parametrize(
    ("result_type", "result"),
    [
        ("scalar", []),
        ("streams", ["no stream"]),
        ("streams", [{"stream": {"app": "a"}}]),
        ("streams", [{"stream": {"app": 1}, "values": []}]),
        ("streams", [{"stream": [], "values": []}]),
        ("streams", [{"stream": {}, "values": [["1"]]}]),
        ("streams", [{"stream": {}, "values": [["x1", "line"]]}]),
        ("streams", [{"stream": {}, "values": [["1" * 21, "line"]]}]),
        ("streams", [{"stream": {}, "values": [["1", 2]]}]),
        ("streams", [{"stream": {}, "values": ["1"]}]),
        ("matrix", ["no series"]),
        ("matrix", [{"metric": {}, "values": "no list"}]),
        ("matrix", [{"metric": {}, "values": [[True, "1"]]}]),
        ("matrix", [{"metric": {}, "values": [["1", "1"]]}]),
        ("matrix", [{"metric": {}, "values": [[1, 1]]}]),
        ("matrix", [{"metric": {}, "values": [[1]]}]),
        ("vector", [{"metric": {}, "value": None}]),
    ],
)
def test_shapes_that_are_no_result(result_type: str, result: list[Any]) -> None:
    with pytest.raises(answer.Broken):
        shaped(result_type, result)


@pytest.mark.parametrize(
    "result",
    [
        [{"metric": {}, "values": []}] * (answer.MAX_SERIES + 1),
        [{"metric": {}, "values": [[1, "1"]] * (answer.MAX_VALUES + 1)}],
    ],
)
def test_a_metric_answer_beyond_the_bounds_is_too_large(result: list[Any]) -> None:
    # a valid answer the hub does not relay whole: the session is told to narrow the query, not that it is broken
    with pytest.raises(TooLarge):
        shaped("matrix", result)


def test_the_login_settings() -> None:
    assert load_config(hub_environ()).loki is None
    found = load_config(
        hub_environ(AGENT_HUB_LOKI_URL="https://logs.example.com:3100/base/", AGENT_HUB_LOKI_PASSWORD="pass word")
    ).loki
    assert found == LokiLogin("https://logs.example.com:3100/base", "agent-hub", "pass word")
    assert "pass word" not in repr(found)
    assert "agent-hub" not in repr(found)
    other = load_config(
        hub_environ(
            AGENT_HUB_LOKI_URL="https://logs.example.com",
            AGENT_HUB_LOKI_USER="agent-hub-2",
            AGENT_HUB_LOKI_PASSWORD="p",
        )
    ).loki
    assert other is not None
    assert other.user == "agent-hub-2"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"AGENT_HUB_LOKI_URL": "https://logs.example.com"}, "must be set together"),
        ({"AGENT_HUB_LOKI_PASSWORD": "p"}, "must be set together"),
        ({"AGENT_HUB_LOKI_URL": "http://logs.example.com", "AGENT_HUB_LOKI_PASSWORD": "p"}, "must be an https URL"),
        (
            {
                "AGENT_HUB_LOKI_URL": "https://logs.example.com",
                "AGENT_HUB_LOKI_PASSWORD": "p",
                "AGENT_HUB_LOKI_USER": "a b",
            },
            "AGENT_HUB_LOKI_USER must be",
        ),
        ({"AGENT_HUB_LOKI_URL": "https://logs.example.com", "AGENT_HUB_LOKI_PASSWORD": "p\n"}, "printable ASCII"),
    ],
)
def test_settings_the_hub_refuses(overrides: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as error:
        load_config(hub_environ(None, **overrides))
    assert "p\n" not in str(error.value)
    assert "a b" not in str(error.value)
