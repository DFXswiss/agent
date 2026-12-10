"""The agent tool's shared refusal of work management (ADR-906 section 11 item 3, work package WM-01) against a hub
double: a route of the feature that the hub answers `404 not_found` - switched off, or an older hub without it - ends
as `hub_refused` with `reason` `work_management_off` and its sentence; every other answer stays what it is."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import work
from agent_platform.errors import NEXT, NEXT_FOR_REASON, PlatformError


class Hub:
    """An account whose `call` answers from a function."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str, object]] = []

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        found: dict[str, Any] = self.answer(method, path, body)
        return found


def refusing(code: str, status: int, **detail: object) -> Any:
    def answer(_method: str, _path: str, _body: object) -> dict[str, Any]:
        error = PlatformError("hub_refused", hub_error=code, status=status)
        error.detail = dict(detail)
        raise error

    return answer


def test_a_route_the_hub_serves_answers() -> None:
    hub = Hub(lambda method, path, body: {"method": method, "path": path, "body": body})
    assert work.call(hub, "GET", "/v1/orgs/o1/boards") == {  # type: ignore[arg-type]
        "method": "GET",
        "path": "/v1/orgs/o1/boards",
        "body": None,
    }
    assert work.call(hub, "POST", "/v1/tasks/rank", {"task_ids": []})["body"] == {"task_ids": []}  # type: ignore[arg-type]
    assert hub.calls == [("GET", "/v1/orgs/o1/boards", None), ("POST", "/v1/tasks/rank", {"task_ids": []})]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/orgs/o1/boards", None),
        ("GET", "/v1/orgs/o1/boards?limit=10&before=abc", None),
        ("GET", "/v1/workgroups/w1/tasks?where=eyJ4IjoxfQ&order=rank", None),
        ("POST", "/v1/tasks/rank", {"task_ids": []}),
        ("PUT", "/v1/orgs/o1/boards/b1?dry_run=1", {"name": "x"}),
    ],
)
def test_a_switched_off_hub_ends_with_the_sentence(method: str, path: str, body: object) -> None:
    """The hub answers a path no route serves `404 not_found` for every method and whatever its query parameters, so
    a command whose route takes parameters ends with the same sentence; the path reaches the hub as it was given."""
    hub = Hub(refusing("not_found", 404))
    with pytest.raises(PlatformError) as error:
        work.call(hub, method, path, body)  # type: ignore[arg-type]
    assert hub.calls == [(method, path, body)]
    document = error.value.to_json()
    assert document == {
        "ok": False,
        "error": "hub_refused",
        "reason": "work_management_off",
        "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
    }
    assert str(document["next"]).startswith("Work management is switched off on this hub")
    assert document["next"] != NEXT["hub_refused"]
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


@pytest.mark.parametrize(
    ("code", "status"),
    [("forbidden", 403), ("request_invalid", 400), ("conflict", 409), ("rate_limited", 429), ("unavailable", 503)],
)
def test_every_other_refusal_stays_what_it_is(code: str, status: int) -> None:
    """Also the `400 request_invalid` of a route the hub serves (a parameter or field it does not take)."""
    hub = Hub(refusing(code, status, pointers=["/status_id"]))
    with pytest.raises(PlatformError) as error:
        work.call(hub, "PUT", "/v1/tasks/t1/fields?x=1", {"status_id": "s1"})  # type: ignore[arg-type]
    assert (error.value.fields, error.value.detail) == (
        {"hub_error": code, "status": status},
        {"pointers": ["/status_id"]},
    )


def test_another_failure_than_a_refusal_stays_what_it_is() -> None:
    def unreachable(_method: str, _path: str, _body: object) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    with pytest.raises(PlatformError) as error:
        work.call(Hub(unreachable), "GET", "/v1/orgs/o1/boards")  # type: ignore[arg-type]
    assert error.value.code == "hub_unreachable"
    # a failure of the tool itself that happens to carry the hub's word is no answer of the hub
    assert not work.missing_route(PlatformError("not_found", hub_error="not_found"))
    assert work.missing_route(PlatformError("hub_refused", hub_error="not_found", status=404))
    assert not work.missing_route(PlatformError("hub_refused", reason="response_invalid"))


def test_the_refusal_names_no_detail_of_the_hub() -> None:
    refusal = work.switched_off()
    assert (refusal.code, refusal.fields, refusal.detail) == ("hub_refused", {"reason": work.REASON}, {})
