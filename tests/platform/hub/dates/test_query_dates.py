"""U-HUB-dates (ADR-906 sections 5 and 6; work package WM-09): the query fields `start` and `due` of the kind `day` at
the hub - a day as it is, a duration and a function of the reader's day by their day in the request's zone, never an
instant -, the order of the list by them with cursors that hold a day, and the condition `due_date_required` of a
workflow transition. The shared vectors (`contracts/vectors/query/evaluate.json`) check the same at the hub and in the
client over every pair of a field and an operator (`tests/platform/hub/tasks/test_query_vectors.py`)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.errors import HubError
from agent_hub.tasks import query
from tests.platform.hub.dates.support import capture, dates, fields, ok, refusal, set_clock, topic
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move

OFF: dict[str, Any] = {"extensions": {"contract": False}}


def _listed(desk: Desk, tree: dict[str, Any], options: dict[str, Any] | None = None, **params: str) -> Any:
    return desk.scene.reader.browser.get(
        f"/v1/workgroups/{desk.wg}/tasks",
        params={"query": json.dumps(tree), "limit": "50", **params},
        **(options or {}),
    )


def _ids(body: dict[str, Any]) -> list[str]:
    return [row["task_id"] for row in body["tasks"]]


def test_a_day_a_duration_and_a_function_of_the_reader_s_day(desk: Desk) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    tasks = {due: capture(desk) for due in ("2026-11-20", "2026-11-21", "2026-11-22")}
    for due, task in tasks.items():
        ok(dates(desk, task, due_date=due, start_date="2026-11-01"))
    plain = capture(desk)

    def selected(where: dict[str, Any], **params: str) -> set[str]:
        return set(_ids(ok(_listed(desk, {"where": where}, None, **params))))

    assert selected({"field": "due", "op": "=", "value": "2026-11-21"}) == {tasks["2026-11-21"]}
    assert selected({"field": "due", "op": "<", "value": {"fn": "startOfDay"}}) == {tasks["2026-11-20"]}
    # on Kiritimati the reader's day is 11-22 already
    assert selected({"field": "due", "op": "<", "value": {"fn": "startOfDay"}}, tz="Pacific/Kiritimati") == {
        tasks["2026-11-20"],
        tasks["2026-11-21"],
    }
    assert selected({"field": "due", "op": ">=", "value": {"duration": "1d"}}) == {tasks["2026-11-22"]}
    assert selected({"field": "due", "op": "empty"}) == {plain}
    assert selected({"field": "start", "op": "not_empty"}) == set(tasks.values())
    assert selected({"not": {"field": "due", "op": "!=", "value": "2026-11-22"}}) == {tasks["2026-11-22"], plain}
    # an instant is no value of a day field; a list neither
    answer = _listed(desk, {"where": {"field": "due", "op": "=", "value": "2026-11-21T00:00:00.000Z"}}, OFF)
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/query/where/value"]})
    answer = _listed(desk, {"where": {"field": "due", "op": "in", "values": ["2026-11-21"]}}, OFF)
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/query/where/op"]})


def test_the_list_is_ordered_by_a_day_page_by_page(desk: Desk) -> None:
    order = {"order": [{"field": "due", "dir": "asc"}]}
    made = []
    for due in ("2026-12-03", None, "2026-12-01", "2026-12-02", "2026-12-01"):
        task = capture(desk)
        if due is not None:
            ok(dates(desk, task, due_date=due))
        made.append((due, task))
    seen: list[str] = []
    before = None
    for _ in range(6):
        params = {"limit": "2", **({"before": before} if before else {})}
        body = ok(
            desk.scene.reader.browser.get(
                f"/v1/workgroups/{desk.wg}/tasks", params={"query": json.dumps(order), **params}
            )
        )
        seen += _ids(body)
        before = body["next_before"]
        if before is None:
            break
    # by the day, a task without one last, within one day the task ID descending
    expected = sorted(
        made, key=lambda item: (item[0] is None, item[0] or "", "".join(chr(255 - ord(c)) for c in item[1]))
    )
    assert seen == [task for _due, task in expected]
    # a cursor holds the day's ordinal; one out of the calendar is refused like any cursor not of this order
    decoded = json.loads(b64u_decode(body_first_cursor(desk, order)))
    for value in (0, 10**12, "x", True):
        forged = b64u_encode(canonical({**decoded, "k": [decoded["k"][0], value]}))
        answer = desk.scene.reader.browser.get(
            f"/v1/workgroups/{desk.wg}/tasks",
            params={"query": json.dumps(order), "limit": "2", "before": forged},
            **OFF,
        )
        assert refusal(answer) == (400, "request_invalid", {"pointers": ["/before"]}), value


def body_first_cursor(desk: Desk, order: dict[str, Any]) -> str:
    body = ok(
        desk.scene.reader.browser.get(
            f"/v1/workgroups/{desk.wg}/tasks", params={"query": json.dumps(order), "limit": "1"}
        )
    )
    return str(body["next_before"])


def test_the_cursor_value_of_every_form() -> None:
    from datetime import UTC, date, datetime  # noqa: PLC0415

    assert query._cursor_value(date(2026, 12, 1)) == date(2026, 12, 1).toordinal()
    assert query._cursor_value(datetime(1970, 1, 1, 0, 0, 1, tzinfo=UTC)) == 1_000_000
    assert query._cursor_value(5) == 5
    with pytest.raises(ValueError, match="ordinal"):
        query._cursor_parts({"id": new_id(), "k": [False, 0], "o": "x"}, ["flag", "day"])
    assert query._cursor_parts({"id": new_id(), "k": [True, None], "o": "x"}, ["flag", "day"])[0] == [True, None]


def test_a_day_field_is_registered_as_its_kind_takes_it() -> None:
    query.configure()
    entry = query.registered()["due"]
    assert query.operators(entry) == ["=", "!=", "<", "<=", ">", ">=", "empty", "not_empty"]
    with pytest.raises(HubError):
        query.parse(json.dumps({"where": {"field": "start", "op": "=", "value": {"duration": "x"}}}))


def test_due_date_required_is_a_condition_of_the_catalog(desk: Desk) -> None:
    flow = Flow(desk)
    flow.transitions = [move(new_id(), None, flow.done, "due_date_required"), move(new_id(), None, flow.todo)]
    flow.saved()
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    task = capture(desk)
    ok(fields(desk, task, {"topic_id": subject}))
    blocked = fields(desk, task, {"status": "completed"})
    assert refusal(blocked)[:2] == (409, "conflict")
    assert blocked.json()["detail"] == {"reason": "condition", "conditions": ["due_date_required"]}
    moves = ok(desk.scene.writer.browser.get(f"/v1/tasks/{task}/transitions"))
    (done,) = [item for item in moves["transitions"] if item["to_status_id"] == flow.done]
    assert done["blocked_by"] == [{"condition": "due_date_required", "field": "due_date"}]
    # the field of the same request satisfies it
    ok(fields(desk, task, {"status": "completed", "due_date": "2026-12-24"}))
