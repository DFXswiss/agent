"""`agent_runner.ci.starts.HubStarts`: the runner relays the hub's starts of checks to the CI controller; while the
hub's switch is off (`404`) it rests `OFF_S` and answers none, a refused end is `ended` or `not_found`, and every other
failure `hub_unavailable`. A start that does not fit is left out, and at most `STARTS_MAX` are relayed, so the largest
answer fits one line of the runner's socket - shown through the CI area's real dispatch (`Area.handle`) and the real
socket framing (`link.serve`, `RunnerLink`)."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.area import Area
from agent_runner.ci.link import LINE_MAX, LinkRefused, RunnerLink, serve
from agent_runner.ci.starts import AGE_MAX, NAMES_MAX, OFF_S, REPO_MAX, STARTS_MAX, HubStarts
from agent_runner.sync.http import HubRefusal, HubTransportError

START = "01930000-0000-7000-8000-000000000001"
ITEM = {
    "id": START,
    "repo": "DFXswiss/agent",
    "number": 7,
    "head_sha": "a" * 40,
    "checks": ["e2e"],
    "created_at": "2026-12-23T18:00:00.000Z",
}


class FakeHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object | None]] = []
        self.answers: list[dict[str, object] | Exception] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self.calls.append((method, target, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _starts(hub: FakeHub, clock: list[float]) -> HubStarts:
    return HubStarts(hub, lambda _text: None, clock=lambda: clock[0])


def test_the_open_starts_are_read_and_checked() -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"starts": [ITEM, {"id": 1}], "cut": False}]
    found = asyncio.run(_starts(hub, clock).open())
    assert found == [{"id": START, "repo": "dfxswiss/agent", "number": 7, "head_sha": "a" * 40, "checks": ["e2e"]}]
    assert hub.calls == [("GET", "/v1/device/ci-starts", None)]


def test_the_hub_s_own_starts_are_relayed_apart_and_without_names() -> None:
    """ADR-3419: a start the hub ordered itself orders the light checks, which only the controller knows. It never is
    among the members' starts, which name their checks (ADR-4552); names it carries are dropped."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    own = {**ITEM, "id": START[:-1] + "2"}
    hub.answers = [{"starts": [ITEM], "automatic": [own, {**own, "number": 0}], "cut": False}, HubRefusal(404, "x")]
    answer = asyncio.run(area.handle("starts", {}))
    assert [start["id"] for start in answer["starts"]] == [START]
    assert answer["automatic"] == [
        {"id": own["id"], "repo": "dfxswiss/agent", "number": 7, "head_sha": "a" * 40},
    ]
    with pytest.raises(LinkRefused):
        asyncio.run(area.handle("starts", {}))
    assert starts.automatic == []  # a failed read relays nothing of the last one


def test_both_lists_together_keep_the_bound_of_one_line() -> None:
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    many = [_largest(index) for index in range(STARTS_MAX)]
    hub.answers = [{"starts": many[:5], "automatic": many, "cut": True}]
    assert len(asyncio.run(starts.open())) == 5
    assert starts.automatic is not None
    assert len(starts.automatic) == STARTS_MAX - 5


def test_a_hub_that_does_not_list_its_own_starts_apart_is_relayed_as_such() -> None:
    """A hub from before the list `automatic` puts its own starts among the members', so the controller must not take
    a missing list for "none of them is the hub's own"."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    hub.answers = [{"starts": [ITEM], "cut": False}, {"starts": [ITEM], "automatic": [], "cut": False}]
    assert asyncio.run(area.handle("starts", {}))["automatic"] is None
    assert asyncio.run(area.handle("starts", {}))["automatic"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"id": "not-a-uuid7"},
        {"repo": "no-slash"},
        {"repo": "a" * 39 + "/" + "b" * 101},
        {"repo": "ünicode/name"},
        {"head_sha": "A" * 40},
        {"number": True},
        {"number": 0},
        {"number": 2_147_483_648},
        {"checks": "e2e"},
        {"checks": ["e2e"] * (NAMES_MAX + 1)},
        {"checks": ["E2E"]},
        {"checks": ["x" * 41]},
        {"checks": [7]},
    ],
)
def test_a_start_that_does_not_fit_is_left_out(change: dict[str, Any]) -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"starts": [{**ITEM, **change}], "cut": False}]
    assert asyncio.run(_starts(hub, clock).open()) == []


def test_an_answer_without_a_list_relays_none() -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"cut": False}]
    assert asyncio.run(_starts(hub, clock).open()) == []


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A directory with a short path (a Unix socket path is limited to about 100 bytes)."""
    path = Path(tempfile.mkdtemp(prefix="ci-", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _largest(index: int) -> dict[str, Any]:
    """A start of the largest size the hub stores: the longest repository, a SHA-256 head, 20 names of 40 characters."""
    return {
        "id": f"01930000-0000-7000-8000-{index:012x}",
        "repo": "o" * 39 + "/" + "n" * (REPO_MAX - 40),
        "number": 2_147_483_647,
        "head_sha": "f" * 64,
        "checks": [f"{name:x<40}"[:40] for name in (f"c{n:02d}" for n in range(NAMES_MAX))],
        "created_at": "2026-12-23T18:00:00.000Z",
    }


def _area(hub: FakeHub) -> Area:
    starts = HubStarts(hub, lambda _text: None, clock=lambda: 0.0)
    return Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]


def test_the_largest_batch_fits_one_line_of_the_socket(short_dir: Path) -> None:
    """More starts than `STARTS_MAX`, each of the largest size, through the area's dispatch and the real socket: the
    controller gets `STARTS_MAX` of them intact, on a line well below `LINE_MAX`."""
    hub = FakeHub()
    hub.answers = [{"starts": [_largest(index) for index in range(STARTS_MAX + 5)], "cut": True}]
    area = _area(hub)
    failures: list[str] = []

    async def main() -> dict[str, Any]:
        path = short_dir / "ci.sock"
        server = await serve(path, area.handle, gid=None, failed=lambda op, error: failures.append(op))
        try:
            return await RunnerLink(path, timeout=5.0).call("starts")
        finally:
            server.close()
            await server.wait_closed()

    answer = asyncio.run(main())
    assert failures == []
    assert [start["id"] for start in answer["starts"]] == [_largest(index)["id"] for index in range(STARTS_MAX)]
    assert answer["starts"][0]["checks"] == _largest(0)["checks"]
    line = json.dumps(answer, separators=(",", ":")).encode() + b"\n"
    assert len(line) < LINE_MAX // 2  # the arithmetic of `STARTS_MAX`: about 24 KiB


def test_the_area_relays_an_end_and_refuses_one_that_does_not_fit(short_dir: Path) -> None:
    hub = FakeHub()
    hub.answers = [{"state": "taken", "automatic": True}, {"state": "refused"}]
    area = _area(hub)
    refused: list[str] = []

    async def main() -> list[dict[str, Any]]:
        path = short_dir / "ci.sock"
        server = await serve(path, area.handle, gid=None, failed=lambda op, error: None)
        link = RunnerLink(path, timeout=5.0)
        try:
            for body in (
                {"start_id": "bad", "outcome": "taken", "reason": None},
                {"start_id": START, "outcome": "kept", "reason": None},
                {"start_id": START, "outcome": "taken", "reason": "unknown_check"},
                {"start_id": START, "outcome": "refused", "reason": None},
                {"start_id": START, "outcome": "refused", "reason": "not_the_head"},
            ):
                with pytest.raises(LinkRefused) as caught:
                    await link.call("start_end", **body)
                refused.append(caught.value.code)
            return [
                await link.call("start_end", start_id=START, outcome="taken", reason=None),
                await link.call("start_end", start_id=START, outcome="refused", reason="unknown_check"),
            ]
        finally:
            server.close()
            await server.wait_closed()

    answers = asyncio.run(main())
    assert refused == ["request_invalid"] * 5
    # an older hub does not say whose start it is
    assert [(answer["state"], answer["automatic"]) for answer in answers] == [("taken", True), ("refused", None)]
    assert [call[2] for call in hub.calls] == [
        {"outcome": "taken", "reason": None},
        {"outcome": "refused", "reason": "unknown_check"},
    ]


def test_the_area_relays_whether_the_hub_offers_the_start_action() -> None:
    """`action` is what ends the comment command in the controller: false while the hub answers `404` (its switch
    `ci_start_action` off) and while the read rests, true once the hub answers the starts, also without any."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    hub.answers = [HubRefusal(404, "not_found")]
    assert asyncio.run(area.handle("starts", {})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": False,
    }
    clock[0] = OFF_S - 1
    assert asyncio.run(area.handle("starts", {})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": False,
    }
    clock[0] = OFF_S
    hub.answers = [{"starts": [], "automatic": [], "cut": False}, HubRefusal(404, "not_found")]
    assert asyncio.run(area.handle("starts", {})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": True,
    }
    clock[0] = OFF_S + 1  # the way back: the hub answers `404` again
    assert asyncio.run(area.handle("starts", {})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": False,
    }


def test_a_fresh_read_asks_the_hub_while_the_read_rests() -> None:
    """The activation within `OFF_S` of a `404`: the plain read still rests and relays `action` false, a read with
    `fresh` (the controller's, before it accepts a comment command) asks the hub and relays `action` true."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    hub.answers = [HubRefusal(404, "not_found")]
    assert asyncio.run(area.handle("starts", {})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": False,
    }
    clock[0] = 1.0  # the activation: the hub offers the starts from now on
    hub.answers = [{"starts": [], "automatic": [], "cut": False}]
    assert asyncio.run(area.handle("starts", {})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": False,
    }
    assert len(hub.calls) == 1  # the plain read rests
    assert asyncio.run(area.handle("starts", {"fresh": True})) == {
        "starts": [],
        "automatic": [],
        "reruns": [],
        "session_reruns": [],
        "past_review": [],
        "poll_only": [],
        "action": True,
    }
    assert len(hub.calls) == 2


def test_an_area_without_the_hub_starts_answers_unknown_op() -> None:
    area = Area(workvms=None, enqueue_audit=None, log=[].append)  # type: ignore[arg-type]
    for op, body in (("starts", {}), ("start_end", {"start_id": START, "outcome": "taken", "reason": None})):
        with pytest.raises(LinkRefused) as refused:
            asyncio.run(area.handle(op, body))
        assert refused.value.code == "unknown_op"


def test_while_the_switch_is_off_the_read_rests() -> None:
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    hub.answers = [HubRefusal(404, "not_found")]
    assert asyncio.run(starts.open()) == []
    clock[0] = OFF_S - 1
    assert asyncio.run(starts.open()) == []
    assert len(hub.calls) == 1  # not asked again within `OFF_S`
    clock[0] = OFF_S
    hub.answers = [{"starts": [ITEM], "cut": False}]
    assert len(asyncio.run(starts.open())) == 1


@pytest.mark.parametrize(
    ("failure", "code"),
    [(HubRefusal(409, "conflict"), "ended"), (HubRefusal(404, "not_found"), "not_found")],
)
def test_a_refused_end_names_why(failure: Exception, code: str) -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [failure]
    with pytest.raises(LinkRefused) as refused:
        asyncio.run(_starts(hub, clock).end(START, "taken", None))
    assert refused.value.code == code


def test_an_end_reaches_the_hub_once() -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"state": "refused", "automatic": False}]
    assert asyncio.run(_starts(hub, clock).end(START, "refused", "unknown_check")) == ("refused", False)
    assert hub.calls == [("POST", f"/v1/device/ci-starts/{START}", {"outcome": "refused", "reason": "unknown_check"})]


@pytest.mark.parametrize("failure", [HubRefusal(503, "unavailable"), HubTransportError("hub_unreachable")])
def test_any_other_failure_is_hub_unavailable(failure: Any) -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [failure, failure]
    starts = _starts(hub, clock)
    for call in (starts.open(), starts.end(START, "taken", None)):
        with pytest.raises(LinkRefused) as refused:
            asyncio.run(call)
        assert refused.value.code == "hub_unavailable"


def test_the_reruns_are_relayed_apart_with_their_workgroup() -> None:
    """ADR-889, addendum of 2026-12-29: a rerun without a name or without its workgroup is left out, and the lists
    together hold at most `STARTS_MAX`."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    wg = START[:-1] + "9"
    again = {**ITEM, "id": START[:-1] + "3", "wg_id": wg}
    broken = [{**again, "checks": []}, {**again, "wg_id": None}, ITEM]
    hub.answers = [
        {"starts": [ITEM], "automatic": [], "reruns": [again, *broken], "cut": False},
        {"starts": [ITEM], "automatic": [], "reruns": [again] * 30, "cut": True},
        {"starts": [ITEM], "reruns": [again], "session_reruns": [{**again, "id": START[:-1] + "4"}, *broken]},
        {"starts": [ITEM], "reruns": [again], "session_reruns": [again] * 30},
        {"starts": [ITEM], "automatic": [], "cut": False},
    ]
    found = asyncio.run(area.handle("starts", {}))
    assert [start["id"] for start in found["starts"]] == [START]
    assert [(start["id"], start["wg_id"], start["checks"]) for start in found["reruns"]] == [(again["id"], wg, ["e2e"])]
    assert len(asyncio.run(area.handle("starts", {}))["reruns"]) == STARTS_MAX - 1
    apart = asyncio.run(area.handle("starts", {}))
    assert [start["id"] for start in apart["reruns"]] == [again["id"]]
    assert [start["id"] for start in apart["session_reruns"]] == [START[:-1] + "4"]
    assert len(asyncio.run(area.handle("starts", {}))["session_reruns"]) == STARTS_MAX - 2
    none = asyncio.run(area.handle("starts", {}))
    assert (none["reruns"], none["session_reruns"]) == ([], [])


def test_the_starts_past_the_review_rule_are_relayed_apart() -> None:
    """ADR-4463: an admin's start stands with its workgroup in a list of its own, also without names (stored before
    ADR-4552; the controller ends it), after the others and within the same bound of `STARTS_MAX`; one without a
    workgroup is dropped, and a hub from before the list sends none."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    past = {**ITEM, "id": START[:-1] + "5", "wg_id": START[:-1] + "9", "checks": []}
    past["created_at"] = "2026-12-30T12:00:00.000Z"
    broken = [{**past, "head_sha": "nope"}, {**past, "wg_id": "nope"}, ITEM, "nope"]
    ages = [0, 3_599_999, AGE_MAX, None, "now", True, -1, 1.5, AGE_MAX + 1]
    hub.answers = [
        {"starts": [], "past_review": [past, *({**past, "age_ms": age} for age in ages)]},  # the first: an older hub
        {"starts": [], "past_review": [{**past, "created_at": said} for said in (past["created_at"], None, "now", 7)]},
        {"starts": [ITEM], "automatic": [], "past_review": [past, *broken], "cut": False},
        {"starts": [ITEM], "automatic": [], "past_review": [past] * 30, "cut": True},
        {"starts": [ITEM], "automatic": [], "cut": False},
    ]
    found = asyncio.run(area.handle("starts", {}))
    assert [start["age_ms"] for start in found["past_review"]] == [None, 0, 3_599_999, AGE_MAX, *[None] * 6]
    found = asyncio.run(area.handle("starts", {}))
    assert [start["created_at"] for start in found["past_review"]] == [past["created_at"], None, None, None]
    found = asyncio.run(area.handle("starts", {}))
    assert [start["id"] for start in found["starts"]] == [START]
    assert [(start["id"], start["wg_id"], start["checks"]) for start in found["past_review"]] == [
        (past["id"], past["wg_id"], [])
    ]
    assert len(asyncio.run(area.handle("starts", {}))["past_review"]) == STARTS_MAX - 1
    assert asyncio.run(area.handle("starts", {}))["past_review"] == []


def test_the_starts_the_hub_refused_before_are_relayed_apart() -> None:
    """ADR-4463: such a start never stands in `starts` or `reruns`, where a controller from before the list would take
    it without comparing the workgroup and read GitHub for it; one without a workgroup is dropped, and so is a rerun
    without a name."""
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    area = Area(workvms=None, enqueue_audit=None, log=[].append, starts=starts)  # type: ignore[arg-type]
    given = {**ITEM, "id": START[:-1] + "5", "wg_id": START[:-1] + "9", "checks": []}
    again = {**given, "id": START[:-1] + "6", "checks": ["e2e"], "rerun": True, "by_admin": True, "outside": False}
    given["outside"], unsaid = True, {**given, "outside": "yes"}
    broken = [{**given, "head_sha": "nope"}, {**given, "wg_id": "nope"}, {**given, "rerun": True}, ITEM, "nope"]
    hub.answers = [
        {"starts": [ITEM], "automatic": [], "poll_only": [given, again, unsaid, *broken], "cut": False},
        {"starts": [ITEM], "automatic": [], "poll_only": [given] * 30, "cut": True},
        {"starts": [ITEM], "automatic": [], "cut": False},
    ]
    found = asyncio.run(area.handle("starts", {}))
    assert [start["id"] for start in found["starts"]] == [START]
    names = ("id", "wg_id", "checks", "rerun", "by_admin", "outside")
    assert [tuple(start[name] for name in names) for start in found["poll_only"]] == [
        (given["id"], given["wg_id"], [], False, False, True),
        (again["id"], given["wg_id"], ["e2e"], True, True, False),
        (given["id"], given["wg_id"], [], False, False, None),  # a hub that does not say it
    ]
    assert len(asyncio.run(area.handle("starts", {}))["poll_only"]) == STARTS_MAX - 1
    assert asyncio.run(area.handle("starts", {}))["poll_only"] == []


@pytest.mark.parametrize(
    "reason",
    [
        "other_workgroup",
        "not_from_session",
        "pull_request_left",
        "repository_not_served",
        "head_not_synced",
    ],
)
def test_every_reason_of_the_controller_reaches_the_hub(reason: str) -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"state": "refused", "automatic": False}]
    assert asyncio.run(_starts(hub, clock).end(START, "refused", reason)) == ("refused", False)
    assert hub.calls[0][2] == {"outcome": "refused", "reason": reason}


def test_a_hub_that_refuses_the_body_is_told_apart_from_one_that_is_away() -> None:
    """A hub from before a reason answers `400 request_invalid`: the controller then gives the reason that hub knows
    instead of asking the same for ever."""
    hub, clock = FakeHub(), [0.0]
    hub.answers = [HubRefusal(400, "request_invalid"), HubRefusal(503, "unavailable")]
    for code in ("request_invalid", "hub_unavailable"):
        with pytest.raises(LinkRefused) as refused:
            asyncio.run(_starts(hub, clock).end(START, "refused", "other_workgroup"))
        assert refused.value.code == code
