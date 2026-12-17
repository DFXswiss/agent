"""The agent tool's commands of the dates and the timeline (ADR-906 section 5, work package WM-09) against the hub
double: what each command sends - the dates, the window, the reader's time zone -, the refusals it gives a reason, the
pages of `--all`, and that an answer of the hub which does not fit is refused instead of shown. The commands against
the real hub: `realhub/test_dates_realhub.py`."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from agent_hub.dates import timeline as hub_timeline
from agent_platform import dates, querydays
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User

TASK, ORG, WG, TOPIC, EPIC = uuid7(), uuid7(), uuid7(), uuid7(), uuid7()
ROW = {"task_id": TASK, "org_id": ORG, "wg_id": WG, "number": 7, "start_date": "2026-12-01", "due_date": "2026-12-24"}
READER = {"task_id": TASK, "overdue": False, "children": {"total": 0, "todo": 0, "inProgress": 0, "completed": 0}}
PAGE: Json = {
    "rows": [{"task": ROW, "span": {"start": "2026-12-01", "due": "2026-12-24", "from_children": False}}],
    "readers": [READER],
    "links": [],
    "summary": {"epics_open": 1, "due_in_window": 1, "late_links": 0},
    "window": {"from": "2026-12-01", "to": "2027-03-01"},
    "next_cursor": None,
    "total": 1,
}


class Double:
    """The routes of the feature on the hub double: each answers what the test set, and records its query and body."""

    def __init__(self, hub: HubFake) -> None:
        self.hub = hub
        hub.tasks[TASK] = {"task": ROW, "reader": READER}
        self.answers: dict[str, tuple[int, Json] | Callable[[Request], tuple[int, Json]]] = {
            "PUT fields": (200, {"task": ROW}),
            "GET timeline": (200, PAGE),
        }
        self.seen: list[tuple[str, dict[str, str], Any]] = []
        for method, path, name in (
            ("PUT", rf"/v1/tasks/{TASK}/fields", "PUT fields"),
            ("GET", rf"/v1/orgs/{ORG}/topics/{TOPIC}/timeline", "GET timeline"),
        ):
            hub.add_route(method, path, self.handler(name))

    def handler(self, name: str) -> Any:
        def handle(request: Request, body: Any) -> tuple[int, Json]:
            self.seen.append((name, dict(request.query), body))
            found = self.answers[name]
            return found(request) if callable(found) else found

        return handle

    def queries(self, name: str) -> list[dict[str, str]]:
        return [query for found, query, _body in self.seen if found == name]

    def bodies(self, name: str) -> list[Any]:
        return [body for found, _query, body in self.seen if found == name]


@pytest.fixture
def paired(tool: Tool, hub: HubFake, account: User) -> Iterator[Account]:
    found = Account.open(Home.from_env(tool.env))
    try:
        yield found
    finally:
        found.close()


@pytest.fixture
def double(hub: HubFake) -> Double:
    return Double(hub)


def refusal(error: pytest.ExceptionInfo[PlatformError]) -> tuple[str, Any]:
    return error.value.code, error.value.fields.get("reason")


def _task_queries(hub: HubFake) -> list[dict[str, str]]:
    return [
        request.query for request in hub.requests if request.method == "GET" and request.path == f"/v1/tasks/{TASK}"
    ]


def test_the_bounds_are_the_hubs() -> None:
    assert (dates.WINDOW_MAX, dates.PAGE_MAX) == (hub_timeline.WINDOW_MAX, hub_timeline.PAGE_MAX)


def test_the_dates_are_sent_cleared_and_answered_with_the_reader_s_zone(
    paired: Account, double: Double, hub: HubFake
) -> None:
    found = dates.task_dates(paired, TASK, start="2026-12-01", due="none", tz="Europe/Zurich")
    assert double.bodies("PUT fields") == [{"start_date": "2026-12-01", "due_date": None}]
    assert _task_queries(hub)[-1] == {"tz": "Europe/Zurich"}
    assert (found["start_date"], found["due_date"], found["overdue"], found["tz"]) == (
        "2026-12-01",
        "2026-12-24",
        False,
        "Europe/Zurich",
    )
    assert found["task"]["handle"] == "#7"
    # without dates nothing is written; without --tz the machine's zone is named
    dates.task_dates(paired, TASK)
    assert len(double.bodies("PUT fields")) == 1
    assert _task_queries(hub)[-1] == {"tz": querydays.machine_zone()}


@pytest.mark.parametrize("value", ["2026-02-31", "24.12.2026", "1899-12-31", "3000-01-01", "tomorrow", ""])
def test_a_date_out_of_form_is_refused_before_any_request(paired: Account, double: Double, value: str) -> None:
    with pytest.raises(PlatformError) as error:
        dates.task_dates(paired, TASK, due=value)
    assert refusal(error) == ("invalid_argument", "due_invalid")
    with pytest.raises(PlatformError) as error:
        dates.task_dates(paired, TASK, start=value)
    assert refusal(error) == ("invalid_argument", "start_invalid")
    assert double.seen == []


def test_the_hub_s_refusals_get_a_reason(paired: Account, double: Double) -> None:
    double.answers["PUT fields"] = (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/start_date", "/due_date"]}},
    )
    with pytest.raises(PlatformError) as error:
        dates.task_dates(paired, TASK, start="2026-12-25", due="2026-12-24")
    assert refusal(error) == ("hub_refused", "dates_order")
    assert NEXT_FOR_REASON[("hub_refused", "dates_order")]
    double.answers["GET timeline"] = (400, {"error": "request_invalid", "detail": {"pointers": ["/tz"]}})
    with pytest.raises(PlatformError) as error:
        dates.timeline(paired, ORG, TOPIC, tz="UTC")
    assert refusal(error) == ("hub_refused", "tz_invalid")
    for answer in (
        (400, {"error": "request_invalid", "detail": {"pointers": ["/from"]}}),
        (400, {"error": "request_invalid", "detail": {}}),
        (404, {"error": "not_found"}),
    ):
        double.answers["GET timeline"] = answer
        with pytest.raises(PlatformError) as error:
            dates.timeline(paired, ORG, TOPIC, tz="UTC")
        assert error.value.fields.get("reason") is None


def test_the_timeline_sends_its_window_and_reads_every_page(paired: Account, double: Double) -> None:
    second = {**PAGE, "next_cursor": None}
    first = {
        **PAGE,
        "next_cursor": "abc",
        "links": [{"link_id": EPIC, "from_task_id": TASK, "to_task_id": TASK, "late": True}],
    }

    def page(request: Request) -> tuple[int, Json]:
        return 200, (second if request.query.get("cursor") == "abc" else first)

    double.answers["GET timeline"] = page
    found = dates.timeline(
        paired, ORG, TOPIC, epic=EPIC, first="2026-12-01", last="2027-03-01", tz="UTC", limit=1, every=True
    )
    assert double.queries("GET timeline") == [
        {"tz": "UTC", "from": "2026-12-01", "to": "2027-03-01", "parent": EPIC, "limit": "1"},
        {"tz": "UTC", "from": "2026-12-01", "to": "2027-03-01", "parent": EPIC, "limit": "1", "cursor": "abc"},
    ]
    assert len(found["rows"]) == 2
    assert len(found["links"]) == 1
    row = found["rows"][0]
    assert (row["span"], row["overdue"], row["children"]["total"]) == (PAGE["rows"][0]["span"], False, 0)
    assert (found["summary"], found["total"], found["next_cursor"], found["tz"]) == (PAGE["summary"], 1, None, "UTC")
    # one page with a cursor
    dates.timeline(paired, ORG, TOPIC, cursor="abc", tz="UTC")
    assert double.queries("GET timeline")[-1] == {"tz": "UTC", "cursor": "abc"}


def test_all_reads_at_most_its_pages(paired: Account, double: Double, monkeypatch: pytest.MonkeyPatch) -> None:
    double.answers["GET timeline"] = (200, {**PAGE, "next_cursor": "again"})
    monkeypatch.setattr(dates, "ALL_PAGES", 3)
    found = dates.timeline(paired, ORG, TOPIC, tz="UTC", every=True)
    assert len(double.queries("GET timeline")) == 3
    assert found["next_cursor"] == "again"


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"first": "2026-12-01"}, "window_invalid"),
        ({"last": "2026-12-01"}, "window_invalid"),
        ({"first": "2026-12-1", "last": "2026-12-31"}, "from_invalid"),
        ({"first": "2026-12-01", "last": "x"}, "to_invalid"),
        ({"limit": 0}, "limit_invalid"),
        ({"limit": 101}, "limit_invalid"),
        ({"tz": "Mars/Base"}, "tz_invalid"),
    ],
)
def test_the_timeline_s_options_are_checked_before_any_request(
    paired: Account, double: Double, options: dict[str, Any], reason: str
) -> None:
    with pytest.raises(PlatformError) as error:
        dates.timeline(paired, ORG, TOPIC, **options)
    assert refusal(error)[1] == reason
    assert double.seen == []


@pytest.mark.parametrize(
    "answer",
    [
        {**PAGE, "rows": "x"},
        {**PAGE, "readers": []},
        {**PAGE, "rows": ["x"]},
        {**PAGE, "rows": [{"task": "x", "span": None}]},
        {**PAGE, "readers": [{**READER, "task_id": EPIC}]},
        {**PAGE, "readers": [{**READER, "overdue": "no"}]},
        {**PAGE, "rows": [{"task": {**ROW, "due_date": "tomorrow"}, "span": None}]},
        {**PAGE, "rows": [{"task": {**ROW, "start_date": 5}, "span": None}]},
    ],
)
def test_an_answer_that_does_not_fit_is_refused(paired: Account, double: Double, answer: Json) -> None:
    double.answers["GET timeline"] = (200, answer)
    with pytest.raises(PlatformError) as error:
        dates.timeline(paired, ORG, TOPIC, tz="UTC")
    assert refusal(error) == ("hub_refused", "response_invalid")


def test_a_task_answer_that_does_not_fit_is_refused(paired: Account, double: Double, hub: HubFake) -> None:
    for answer in ({"task": "x", "reader": READER}, {"task": ROW, "reader": {"task_id": TASK}}, {"task": ROW}):
        hub.tasks[TASK] = answer
        with pytest.raises(PlatformError) as error:
            dates.task_dates(paired, TASK, tz="UTC")
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_the_commands(tool: Tool, double: Double, account: User) -> None:
    """The two commands through the command line, on a hub that serves work management (the double's own
    configuration)."""
    code, found = tool.run("task", "dates", "--task", TASK, "--due", "2026-12-24", "--tz", "UTC")
    assert (code, found["due_date"], found["tz"]) == (0, "2026-12-24", "UTC")
    code, shown = tool.run(
        "timeline", "show", "--org", ORG, "--topic", TOPIC, "--from", "2026-12-01", "--to", "2027-01-01", "--all"
    )
    assert (code, shown["total"]) == (0, 1), shown
