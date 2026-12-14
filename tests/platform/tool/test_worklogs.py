"""The agent tool's commands of time logging and estimates (ADR-906 section 9, work package WM-16b) against the hub
double: the units it reads and writes, what each command sends, the refusals it gives a reason, and that an answer of
the hub which does not fit is refused instead of shown. The commands against the real hub:
`realhub/test_worklogs_realhub.py`."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from agent_hub.worklogs import store
from agent_platform import worklogs
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User

TASK, ORG, WG, BOB, LOG = uuid7(), uuid7(), uuid7(), uuid7(), uuid7()
TIME = {"original": 28800, "remaining": 23400, "spent": 5400}
ROW = {"task_id": TASK, "org_id": ORG, "wg_id": WG, "number": 7, "time": TIME}
READER = {"task_id": TASK, "time_children": TIME, "time_total": TIME}
STARTED = "2026-12-14T08:00:00.000Z"


def _log(**changes: Any) -> dict[str, Any]:
    return {
        "worklog_id": LOG,
        "user_id": BOB,
        "started_at": STARTED,
        "seconds": 5400,
        "created_at": STARTED,
        "created_by": BOB,
        "voided_at": None,
        "voided_by": None,
        "replaces_id": None,
        **changes,
    }


class Double:
    """The routes of the feature and the task read on the hub double: each answers what the test set, and records its
    body."""

    def __init__(self, hub: HubFake) -> None:
        self.hub = hub
        hub.tasks[TASK] = {"task": ROW, "reader": READER}  # `GET /v1/tasks/{task}` of the double
        self.answers: dict[str, tuple[int, Json] | Callable[[Any], tuple[int, Json]]] = {
            "PUT fields": (200, {"task": ROW})
        }
        self.bodies: list[tuple[str, str, Any]] = []
        for method, path, name in (
            ("PUT", rf"/v1/tasks/{TASK}/fields", "PUT fields"),
            ("GET", rf"/v1/tasks/{TASK}/worklogs", "GET worklogs"),
            ("POST", rf"/v1/tasks/{TASK}/worklogs", "POST worklogs"),
            ("POST", rf"/v1/tasks/{TASK}/worklogs/{LOG}/void", "POST void"),
        ):
            hub.add_route(method, path, self.handler(name))

    def handler(self, name: str) -> Any:
        def handle(request: Request, body: Any) -> tuple[int, Json]:
            self.bodies.append((name, "&".join(f"{k}={v}" for k, v in sorted(request.query.items())), body))
            found = self.answers[name]
            return found(body) if callable(found) else found

        return handle

    def sent(self, name: str) -> Any:
        return [body for found, _query, body in self.bodies if found == name][-1]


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


def test_the_bounds_are_the_hubs() -> None:
    assert (worklogs.ESTIMATE_MAX, worklogs.LOG_MIN, worklogs.LOG_MAX) == (
        store.ESTIMATE_MAX,
        store.LOG_MIN,
        store.LOG_MAX,
    )


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("90", 5400),
        ("1h 30m", 5400),
        ("1h30m", 5400),
        (" 2w 3d 4h 30m ", 2 * 144000 + 3 * 28800 + 4 * 3600 + 1800),
        ("1D", 28800),
        ("0m", 0),
    ],
)
def test_a_duration_is_read_in_the_units_of_work(text: str, seconds: int) -> None:
    assert worklogs.seconds_of(text, low=0, high=worklogs.ESTIMATE_MAX) == seconds


@pytest.mark.parametrize(
    "text",
    # the last two: a fullwidth and an Arabic-Indic digit one, digits of other scripts that `\d` would take
    ["", "h", "1x", "1.5h", "-1h", "1 h 2", "1h,2m", "9999999999m", chr(0xFF11) + "h", chr(0x0661) + "h"],
)
def test_a_duration_out_of_form_is_refused(text: str) -> None:
    with pytest.raises(PlatformError) as error:
        worklogs.seconds_of(text, low=0, high=worklogs.ESTIMATE_MAX)
    assert refusal(error) == ("invalid_argument", "duration_invalid")


def test_a_duration_out_of_range_is_refused() -> None:
    for text, low, high in (("0m", 60, 100), ("2m", 60, 100), ("999999999w", 0, worklogs.ESTIMATE_MAX)):
        with pytest.raises(PlatformError) as error:
            worklogs.seconds_of(text, low=low, high=high)
        assert refusal(error) == ("invalid_argument", "duration_out_of_range")


def test_a_time_is_written_in_the_units_of_work() -> None:
    assert [worklogs.text_of(seconds) for seconds in (0, 59, 60, 5400, 144000 + 28800 + 61)] == [
        "0m",
        "0m",
        "1m",
        "1h 30m",
        "1w 1d 1m",
    ]
    assert worklogs.shown(None) is None
    assert worklogs.shown(3600) == {"seconds": 3600, "text": "1h"}
    for bad in (-1, True, "1", 1.5):
        with pytest.raises(PlatformError) as error:
            worklogs.shown(bad)
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_every_reason_has_its_next_step() -> None:
    for code, reason in (
        ("hub_refused", "worklog_limit"),
        ("hub_refused", "worklog_voided"),
        ("hub_refused", "worklog_not_yours"),
        ("invalid_argument", "duration_invalid"),
        ("invalid_argument", "duration_out_of_range"),
        ("invalid_argument", "adjust_twice"),
        ("invalid_argument", "note_length"),
        ("invalid_argument", "started_invalid"),
        ("invalid_argument", "remaining_without_void"),
    ):
        assert NEXT_FOR_REASON[(code, reason)]


def test_log_work_sends_the_log_and_answers_the_hubs_figures(paired: Account, double: Double) -> None:
    double.answers["POST worklogs"] = lambda body: (
        200,
        {"worklog": _log(worklog_id=body["worklog_id"]), "time": TIME},
    )
    found = worklogs.log_work(paired, TASK, "1h 30m", started=STARTED, user=BOB, remaining="6h", replaces=LOG)
    sent = double.sent("POST worklogs")
    assert sent == {
        "worklog_id": found["worklog"]["worklog_id"],
        "started_at": STARTED,
        "seconds": 5400,
        "user_id": BOB,
        "adjust": "set",
        "remaining_seconds": 21600,
        "replaces_id": LOG,
    }
    # the task's page (`agent_platform.weblinks`), from the organization its row names
    url = f"{paired.origin.rstrip('/')}/o/{ORG}/t/{TASK}"
    assert found["task"] == {"task_id": TASK, "url": url, "number": 7, "handle": "#7"}
    assert found["time"]["remaining"] == {"seconds": 23400, "text": "6h 30m"}
    assert (found["worklog"]["time"], found["worklog"]["note"]) == ({"seconds": 5400, "text": "1h 30m"}, None)
    worklogs.log_work(paired, TASK, "1h", leave=True)
    sent = double.sent("POST worklogs")
    assert sent["adjust"] == "leave"
    assert set(sent) == {"worklog_id", "started_at", "seconds", "adjust"}


def test_log_work_refuses_what_it_cannot_send(paired: Account, double: Double) -> None:
    for options, reason in (
        ({"remaining": "1h", "leave": True}, "adjust_twice"),
        ({"note": ""}, "note_length"),
        ({"note": "x" * 501}, "note_length"),
        ({"started": "2026-12-14"}, "started_invalid"),
    ):
        with pytest.raises(PlatformError) as error:
            worklogs.log_work(paired, TASK, "1h", **options)
        assert refusal(error) == ("invalid_argument", reason)
    assert double.bodies == []


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (
            413,
            {"error": "quota_exceeded", "detail": {"quota": {"scope": "task", "limit": 2000, "used": 2000}}},
            "worklog_limit",
        ),
        (409, {"error": "conflict", "detail": {"reason": "voided"}}, "worklog_voided"),
        (403, {"error": "forbidden"}, "worklog_not_yours"),
        (413, {"error": "quota_exceeded", "detail": {"quota": {"scope": "org", "limit": 1, "used": 1}}}, None),
        (409, {"error": "conflict", "detail": {"reason": "hierarchy"}}, None),
        (409, {"error": "id_conflict"}, None),
    ],
)
def test_the_hubs_refusals_keep_their_code(
    paired: Account, double: Double, status: int, body: Json, reason: str | None
) -> None:
    double.answers["POST worklogs"] = (status, body)
    double.answers["POST void"] = (status, body)
    with pytest.raises(PlatformError) as logged:
        worklogs.log_work(paired, TASK, "1h")
    with pytest.raises(PlatformError) as voided:
        worklogs.void(paired, TASK, LOG)
    for error in (logged, voided):
        assert refusal(error) == ("hub_refused", reason)
        assert error.value.fields["hub_error"] == body["error"]


@pytest.mark.parametrize(
    "answer",
    [
        {"worklog": _log(), "time": TIME},  # another log than the one sent
        {"worklog": _log(seconds=30), "time": TIME},
        {"worklog": {**_log(), "note": "x"}, "time": TIME},
        {"worklog": "x", "time": TIME},
        # the log sent, with a time that does not fit
        {"time": {"original": None, "remaining": None}},
        {"time": {"original": None, "remaining": None, "spent": None}},
        {"time": "x"},
    ],
)
def test_an_answer_that_does_not_fit_is_refused(paired: Account, double: Double, answer: Json) -> None:
    def echo(body: Any) -> tuple[int, Json]:
        return 200, {"worklog": _log(worklog_id=body["worklog_id"]), **answer}

    double.answers["POST worklogs"] = (200, answer) if "worklog" in answer else echo
    with pytest.raises(PlatformError) as error:
        worklogs.log_work(paired, TASK, "1h")
    assert refusal(error) == ("hub_refused", "response_invalid")


def test_a_task_answer_that_does_not_fit_is_refused(paired: Account, double: Double) -> None:
    for row in ({"task_id": TASK}, "x", {**ROW, "org_id": 7}):
        double.hub.tasks[TASK] = {"task": row}
        with pytest.raises(PlatformError) as error:
            worklogs.worklogs(paired, TASK)
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_the_list_with_its_notes(paired: Account, double: Double, monkeypatch: pytest.MonkeyPatch) -> None:
    other = uuid7()
    rows = [_log(), _log(worklog_id=other, voided_at=STARTED, voided_by=BOB)]
    double.answers["GET worklogs"] = (200, {"worklogs": rows, "next_before": "c1", "time": TIME})
    opened = [
        {"seq": 3, "ref": LOG, "body": {"note": "newer"}},
        {"seq": 1, "ref": LOG, "body": {"note": "older"}},
        {"seq": 2, "ref": other, "locked": True},
        {"seq": 4, "ref": uuid7(), "body": {"note": 7}},
    ]
    monkeypatch.setattr(worklogs, "scope_events", lambda *_args: ["item"])
    monkeypatch.setattr(worklogs, "open_all", lambda *_args: (opened, 0))
    found = worklogs.worklogs(paired, TASK, limit=10, before="c0")
    assert double.bodies[-1][1] == "before=c0&limit=10"
    assert [(row["note"], row["note_locked"]) for row in found["worklogs"]] == [("newer", False), (None, True)]
    assert (found["next_before"], found["task"]["handle"]) == ("c1", "#7")
    double.answers["GET worklogs"] = (200, {"worklogs": [], "next_before": None, "time": TIME})
    assert worklogs.worklogs(paired, TASK)["worklogs"] == []
    for answer in (
        {"worklogs": "x", "next_before": None, "time": TIME},
        {"worklogs": [], "next_before": 7, "time": TIME},
    ):
        double.answers["GET worklogs"] = (200, answer)
        with pytest.raises(PlatformError) as error:
            worklogs.worklogs(paired, TASK)
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_a_void(paired: Account, double: Double) -> None:
    double.answers["POST void"] = (200, {"worklog": _log(voided_at=STARTED, voided_by=BOB), "time": TIME})
    found = worklogs.void(paired, TASK, LOG, remaining="1h")
    assert double.sent("POST void") == {"remaining_seconds": 3600}
    assert found["worklog"]["voided_by"] == BOB
    worklogs.void(paired, TASK, LOG)
    assert double.sent("POST void") == {}
    for answer in (_log(), _log(worklog_id=uuid7(), voided_at=STARTED, voided_by=BOB)):
        double.answers["POST void"] = (200, {"worklog": answer, "time": TIME})
        with pytest.raises(PlatformError) as error:
            worklogs.void(paired, TASK, LOG)
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_an_estimate_and_the_sums(paired: Account, double: Double) -> None:
    found = worklogs.estimate(paired, TASK, original="1d", remaining="none")
    assert double.sent("PUT fields") == {"estimate_seconds": 28800, "remaining_seconds": None}
    assert found["time_children"]["spent"] == {"seconds": 5400, "text": "1h 30m"}
    assert found["time_total"]["original"] == {"seconds": 28800, "text": "1d"}
    before = len(double.bodies)
    worklogs.estimate(paired, TASK)
    assert double.bodies[before:] == []  # a read alone writes nothing
    worklogs.estimate(paired, TASK, remaining="2h")
    assert double.sent("PUT fields") == {"remaining_seconds": 7200}
    for reader in (None, {"time_children": TIME}, {**READER, "time_total": {"spent": None}}):
        double.hub.tasks[TASK] = {"task": ROW, "reader": reader}
        with pytest.raises(PlatformError) as error:
            worklogs.estimate(paired, TASK)
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_the_commands(tool: Tool, double: Double, account: User) -> None:
    """The three commands through the command line, on a hub that serves work management (the double's own
    configuration)."""
    double.answers["GET worklogs"] = (200, {"worklogs": [], "next_before": None, "time": TIME})
    double.answers["POST void"] = (200, {"worklog": _log(voided_at=STARTED, voided_by=BOB), "time": TIME})
    code, listed = tool.run("task", "worklogs", "--task", TASK)
    assert code == 0, listed
    code, voided = tool.run("task", "worklogs", "--task", TASK, "--void", LOG)
    assert (code, voided["worklog"]["voided_by"]) == (0, BOB)
    code, refused = tool.run("task", "worklogs", "--task", TASK, "--remaining", "1h")
    assert (code != 0, refused.get("reason")) == (True, "remaining_without_void")
    code, estimated = tool.run("task", "estimate", "--task", TASK)
    assert code == 0, estimated
