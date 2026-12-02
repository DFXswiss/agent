"""U-RUN-loki-window (ADR-440 section 4): the formal checks of `loki.query` through `operations.checks.check` - each
field of the contract, and the rules between the fields of the time range with a pointer to every field concerned."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_runner.loki import window
from agent_runner.model.selection import load_catalog
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.settings import DEFAULTS

from .kit import session


def _text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


NOW = datetime.now(UTC)
HOUR_AGO = _text(NOW - timedelta(hours=1))
JUST_NOW = _text(NOW - timedelta(seconds=1))


def _request(params: dict[str, Any]) -> checks.CheckRequest:
    return checks.CheckRequest(
        op_type="loki.query",
        params=params,
        session=session(),
        settings=DEFAULTS,
        catalog=load_catalog(None),
        connected=False,
        task_commits=frozenset(),
    )


def _pointers(params: dict[str, Any]) -> list[str]:
    with pytest.raises(CheckFailed) as refused:
        checks.check(_request(params))
    assert refused.value.code == "params_invalid"
    assert refused.value.pointers is not None
    return refused.value.pointers


@pytest.mark.parametrize(
    "params",
    [
        {"query": '{app="api"}'},
        {"query": "x" * 2048, "since_minutes": 1440, "limit": 1000, "direction": "forward", "step": 3600},
        {"query": "~", "since_minutes": 1, "limit": 1, "direction": "backward", "step": 1},
        {"query": '{app="api"}', "start": HOUR_AGO, "end": JUST_NOW},
        {"query": '{app="api"}', "start": _text(NOW - timedelta(days=29)), "end": _text(NOW - timedelta(days=28))},
        {"query": '{app="api"}', "start": _text(NOW - timedelta(hours=24)), "end": _text(NOW)},
        {"query": '{app="api"}', "start": HOUR_AGO, "end": _text(NOW + timedelta(seconds=30))},
    ],
)
def test_valid_queries_pass(params: dict[str, Any]) -> None:
    assert checks.check(_request(params)) == params  # nothing is added: the defaults are the executor's


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        ({}, ["/params/query"]),
        ({"query": ""}, ["/params/query"]),
        ({"query": "x" * 2049}, ["/params/query"]),
        ({"query": "tab\there"}, ["/params/query"]),
        ({"query": "é"}, ["/params/query"]),
        ({"query": "q", "since_minutes": 0}, ["/params/since_minutes"]),
        ({"query": "q", "since_minutes": 1441}, ["/params/since_minutes"]),
        ({"query": "q", "since_minutes": True}, ["/params/since_minutes"]),
        ({"query": "q", "limit": 0}, ["/params/limit"]),
        ({"query": "q", "limit": 1001}, ["/params/limit"]),
        ({"query": "q", "direction": "sideways"}, ["/params/direction"]),
        ({"query": "q", "step": 0}, ["/params/step"]),
        ({"query": "q", "step": 3601}, ["/params/step"]),
        ({"query": "q", "start": "2026-12-01T10:00:00Z", "end": JUST_NOW}, ["/params/start"]),
        ({"query": "q", "tail": True}, ["/params/tail"]),
        # the rules between the fields
        ({"query": "q", "since_minutes": 5, "start": HOUR_AGO}, ["/params/since_minutes", "/params/start"]),
        (
            {"query": "q", "since_minutes": 5, "start": HOUR_AGO, "end": JUST_NOW},
            ["/params/end", "/params/since_minutes", "/params/start"],
        ),
        ({"query": "q", "start": HOUR_AGO}, ["/params/end", "/params/start"]),
        ({"query": "q", "end": JUST_NOW}, ["/params/end", "/params/start"]),
        ({"query": "q", "start": "2026-02-31T10:00:00.000Z", "end": JUST_NOW}, ["/params/start"]),
        ({"query": "q", "start": HOUR_AGO, "end": "2026-02-30T10:00:00.000Z"}, ["/params/end"]),
        ({"query": "q", "start": JUST_NOW, "end": HOUR_AGO}, ["/params/end"]),
        ({"query": "q", "start": JUST_NOW, "end": JUST_NOW}, ["/params/end"]),
        ({"query": "q", "start": HOUR_AGO, "end": _text(NOW + timedelta(minutes=5))}, ["/params/end"]),
        (
            {"query": "q", "start": _text(NOW - timedelta(hours=25)), "end": JUST_NOW},
            ["/params/end", "/params/start"],
        ),
        (
            {"query": "q", "start": _text(NOW - timedelta(days=31)), "end": _text(NOW - timedelta(days=30, hours=12))},
            ["/params/start"],
        ),
    ],
)
def test_invalid_queries_are_refused_with_pointers(params: dict[str, Any], pointers: list[str]) -> None:
    assert _pointers(params) == pointers


def test_the_window_of_checked_parameters() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    assert window.of({"query": "q"}, now) == window.Window(now - timedelta(minutes=60), now)
    assert window.of({"query": "q", "since_minutes": 5}, now) == window.Window(now - timedelta(minutes=5), now)
    span = window.of({"query": "q", "start": "2026-12-02T10:00:00.250Z", "end": "2026-12-02T11:00:00.000Z"}, now)
    assert (span.start.microsecond, span.end.hour, span.seconds()) == (250000, 11, 3600)
    with pytest.raises(CheckFailed) as refused:
        window.check({"query": "q", "end": "x"}, now)
    assert refused.value.message == window.INVALID
