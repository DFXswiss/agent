"""U-HUB-reports (ADR-906 section 7; work package WM-12): every malformed parameter is `400 request_invalid` with its
pointer and every unknown, malformed or foreign ID `404 not_found` - never a failure of the hub: overlong numbers (past
Python's limit of 4300 digits for a conversion), unknown and malformed time zones, odd unicode, days that do not
exist, pages longer than the bound."""

from __future__ import annotations

from typing import Any

import pytest

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.reports.support import project
from tests.platform.hub.sprints.support import scrum, sprint_of, topic
from tests.platform.hub.tasks.support import Desk

OFF: dict[str, Any] = {"extensions": {"contract": False}}
ODD = ("9" * 5000, "-1", "0", "1e3", " 1", "1٣", "été", "\x00", "%", "2026-02-31", "2026-13-01", "")


def _status(desk: Desk, path: str, **params: Any) -> tuple[int, Any]:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}{path}", params=params or None, **OFF)
    assert response.status_code < 500, (path, params, response.text)
    body = response.json()
    return response.status_code, body.get("detail")


@pytest.mark.parametrize("value", ODD)
def test_odd_values_of_every_parameter_are_refused(desk: Desk, value: str) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    for path in (f"/sprints/{sprint}/reports/burndown", f"/sprints/{sprint}/reports/burnup"):
        assert _status(desk, path, tz=value) == (400, {"pointers": ["/tz"]})
        assert _status(desk, path, **{"from": value}) == (400, {"pointers": ["/from"]})
    for name in ("before", "limit"):
        assert _status(desk, f"/boards/{board}/reports/velocity", **{name: value}) == (400, {"pointers": [f"/{name}"]})
    for path in (f"/topics/{topic_id}/reports/cumulative-flow", f"/topics/{topic_id}/reports/created-resolved"):
        assert _status(desk, path, tz=value) == (400, {"pointers": ["/tz"]})
        assert _status(desk, path, **{"from": value, "to": "2026-11-21"}) == (400, {"pointers": ["/from"]})
        assert _status(desk, path, **{"from": "2026-11-21", "to": value}) == (400, {"pointers": ["/to"]})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("limit", "21"),
        ("limit", "0"),
        ("limit", "x"),
        ("limit", "007"),
        ("limit", "1" * 5000),
        ("before", "0"),
        ("before", "2002"),
        ("before", "x"),
        ("before", "-1"),
        ("before", "1" * 5000),
    ],
)
def test_a_velocity_parameter_out_of_form_or_range_names_its_pointer(desk: Desk, name: str, value: str) -> None:
    """03-api.md section 4.6.16: `limit` 1 to 20, `before` 1 to 2001; any other value, malformed or out of range, is
    `400 request_invalid` at its pointer."""
    board, _ = scrum(desk)
    assert _status(desk, f"/boards/{board}/reports/velocity", **{name: value}) == (400, {"pointers": [f"/{name}"]})


@pytest.mark.parametrize(
    "zone",
    [
        "Europe/Nowhere",
        "Mars/Olympus",
        "europe/zurich",
        "localtime",
        "posixrules",
        "Etc/../../etc/passwd",
        "Europe/" + "x" * 40,
    ],
)
def test_unknown_time_zones(desk: Desk, zone: str) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    assert _status(desk, f"/sprints/{sprint}/reports/burndown", tz=zone) == (400, {"pointers": ["/tz"]})
    assert _status(desk, f"/topics/{topic_id}/reports/cumulative-flow", tz=zone) == (400, {"pointers": ["/tz"]})


def test_windows_and_ids(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    path = f"/topics/{topic_id}/reports/created-resolved"
    assert _status(desk, path, **{"from": "2026-01-01", "to": "2026-04-02"})[0] == 200  # 92 days
    assert _status(desk, path, **{"from": "2026-01-01", "to": "2026-04-03"}) == (400, {"pointers": ["/to"]})
    assert _status(desk, path, **{"from": "2026-01-02", "to": "2026-01-01"}) == (400, {"pointers": ["/to"]})
    assert _status(desk, path, **{"to": "2026-01-01"}) == (400, {"pointers": ["/from"]})
    assert _status(desk, path, **{"from": "2026-01-01"}) == (400, {"pointers": ["/to"]})
    assert _status(desk, f"/sprints/{sprint}/reports/burndown", **{"from": "2026-11-21"}) == (
        400,
        {"pointers": ["/from"]},
    )
    assert _status(desk, f"/boards/{board}/reports/velocity", before="2001", limit="20")[0] == 200
    assert _status(desk, f"/boards/{board}/reports/velocity", before="1", limit="1")[0] == 200
    for bad in (new_id(), "x" * 5000, "not-an-id", f"default-{topic_id}", "é"):
        assert _status(desk, f"/sprints/{bad}/reports/burndown")[0] == 404
        assert _status(desk, f"/boards/{bad}/reports/velocity")[0] == 404
        assert _status(desk, f"/topics/{bad}/reports/cumulative-flow")[0] == 404
    other = topic(desk)
    assert _status(desk, f"/topics/{other}/reports/cumulative-flow")[0] == 200
    project(desk)
