"""U-HUB-github-echo (ADR-2032 package S1b, signal 4 of section 5.1 of `github-request-inventory.md`): the echo of the
hub's own writes, matched in memory and measured in comparison only.

Every rule of `agent_hub.github_echo` without a database: which request is a write and of which family and object
(`classify`), which writes a delivery may echo (`keys_of`), the outcome of each write (echoed, late, missing,
unhooked, none) on the relay's frontier, the bounds, the switch and the lines of the textfile. The relay's hand-over
and the clients of the exits are tested against a hub in `monitoring/test_github_echo_relay.py`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from agent_hub import github_echo
from agent_hub.github_echo import (
    COMMENT,
    DROPPED_NAME,
    ECHOED,
    LATE,
    MISSING,
    NONE,
    OPEN_NAME,
    OVERDUE_NAME,
    SECONDS_NAME,
    UNHOOKED,
    WRITES_NAME,
    Arrival,
    Echo,
    Write,
    arrival_of,
    classify,
    keys_of,
)

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
SHA = "A" * 40
REPO = "/repos/DFX-Org/Agent"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def body(value: object) -> bytes:
    return json.dumps(value).encode()


READY_QUERY = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { clientMutationId } }"


@pytest.mark.parametrize(
    ("method", "path", "content", "expected"),
    [
        ("GET", REPO + "/pulls/5", b"", None),
        ("POST", "/app/installations/7/access_tokens", b"", None),
        ("POST", "/app", b"", None),
        ("POST", "/graphql", body({"query": "query { viewer { login } }"}), None),
        ("POST", "/graphql", b"mutation but no JSON", None),
        ("POST", "/graphql", body({"query": 1, "x": "mutation"}), None),
        ("POST", "/graphql", body({"query": "a mutation without a field"}), None),
        (
            "POST",
            "/graphql",
            body({"query": READY_QUERY, "variables": {"id": "PR_1"}}),
            Write("ready", None, "node:PR_1"),
        ),
        (
            "POST",
            "/api/v3/graphql",
            body(
                {
                    "query": READY_QUERY.replace("markPullRequestReadyForReview", "convertPullRequestToDraft"),
                    "variables": {"id": "PR_2"},
                }
            ),
            Write("draft", None, "node:PR_2"),
        ),
        ("POST", "/graphql", body({"query": READY_QUERY, "variables": {}}), Write("other")),
        (
            "POST",
            "/graphql",
            body({"query": "mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { x } }"}),
            Write("queue"),
        ),
        ("POST", "/graphql", body({"query": "mutation { addStar(input: {}) { x } }"}), Write("other")),
        ("PATCH", "/graphql", b"", Write("other")),
        ("PUT", "/user/starred/o/r", b"", Write("other")),
        ("POST", REPO + "/issues/5/comments", b"", Write("comment", "dfx-org/agent", "#5")),
        ("POST", REPO + "/issues/5/labels", b"", Write("labels", "dfx-org/agent", "#5")),
        ("DELETE", REPO + "/issues/5/labels/ci", b"", Write("labels", "dfx-org/agent", "#5")),
        ("PATCH", REPO + "/pulls/5", b"", Write("text", "dfx-org/agent", "#5")),
        ("PATCH", REPO + "/issues/6", b"", Write("text", "dfx-org/agent", "#6")),
        ("PUT", REPO + "/pulls/5/merge", b"", Write("merge", "dfx-org/agent", "#5")),
        ("POST", REPO + "/statuses/" + SHA, b"", Write("status", "dfx-org/agent", SHA.lower())),
        ("PATCH", REPO + "/check-runs/77", b"", Write("check_run", "dfx-org/agent", "77")),
        (
            "POST",
            REPO + "/check-runs",
            body({"head_sha": SHA}),
            Write("check_run", "dfx-org/agent", "sha:" + SHA.lower()),
        ),
        ("POST", REPO + "/check-runs", body({"name": "x"}), Write("other", "dfx-org/agent")),
        ("POST", REPO + "/actions/workflows/ci.yml/dispatches", b"", Write("dispatch", "dfx-org/agent", "ci.yml")),
        ("POST", REPO + "/actions/runs/9/rerun-failed-jobs", b"", Write("run", "dfx-org/agent", "9")),
        ("POST", REPO + "/actions/runs/9/cancel", b"", Write("run", "dfx-org/agent", "9")),
        ("PATCH", REPO + "/git/refs/heads/x", b"", Write("ref", "dfx-org/agent", "refs/heads/x")),
        ("DELETE", REPO + "/git/refs/heads/x", b"", Write("ref", "dfx-org/agent", "refs/heads/x")),
        (
            "POST",
            REPO + "/git/refs",
            body({"ref": "refs/heads/y", "sha": SHA}),
            Write("ref", "dfx-org/agent", "refs/heads/y"),
        ),
        ("POST", REPO + "/git/refs", body([1]), Write("other", "dfx-org/agent")),
        ("POST", REPO + "/git/trees", b"", Write("git", "dfx-org/agent")),
        ("POST", REPO + "/git/blobs", b"", Write("git", "dfx-org/agent")),
        ("DELETE", REPO + "/issues/5/comments", b"", Write("other", "dfx-org/agent")),
        ("POST", REPO + "/pulls", b"", Write("other", "dfx-org/agent")),
        ("POST", REPO, b"", Write("other", "dfx-org/agent")),
    ],
)
def test_a_request_is_a_write_of_its_family_and_object(
    method: str, path: str, content: bytes, expected: Write | None
) -> None:
    assert classify(method, path, content) == expected


def pull(action: str, **item: Any) -> dict[str, Any]:
    return {"action": action, "pull_request": {"number": 5, "node_id": "PR_1", **item}}


@pytest.mark.parametrize(
    ("event", "action", "payload", "expected"),
    [
        ("issue_comment", "created", {"issue": {"number": 5}}, [("comment", "#5")]),
        ("issue_comment", "edited", {"issue": {"number": 5}}, []),
        ("issue_comment", "created", {"issue": {"number": True}}, []),
        ("pull_request", "labeled", pull("labeled"), [("text", "#5"), ("labels", "#5")]),
        ("pull_request", "unlabeled", pull("unlabeled"), [("text", "#5"), ("labels", "#5")]),
        ("pull_request", "edited", pull("edited"), [("text", "#5")]),
        ("pull_request", "closed", pull("closed", merged=True), [("text", "#5"), ("merge", "#5")]),
        ("pull_request", "closed", pull("closed", merged=False), [("text", "#5")]),
        ("pull_request", "ready_for_review", pull("ready_for_review"), [("ready", "node:PR_1")]),
        ("pull_request", "converted_to_draft", pull("converted_to_draft"), [("draft", "node:PR_1")]),
        ("pull_request", "ready_for_review", {"pull_request": {"number": 5}}, []),
        ("pull_request", "opened", pull("opened"), []),
        ("pull_request", "edited", {"number": 8, "pull_request": {}}, [("text", "#8")]),
        ("issues", "labeled", {"issue": {"number": 6}}, [("text", "#6"), ("labels", "#6")]),
        ("issues", "closed", {"issue": {"number": 6, "merged": True, "node_id": "I_1"}}, [("text", "#6")]),
        ("issues", "edited", {"issue": "x"}, []),
        ("push", None, {"ref": "refs/heads/x"}, [("ref", "refs/heads/x")]),
        ("push", None, {}, []),
        ("status", None, {"sha": SHA}, [("status", SHA.lower())]),
        ("status", None, {"sha": ""}, []),
        (
            "check_run",
            "created",
            {"check_run": {"id": 77, "head_sha": SHA}},
            [("check_run", "77"), ("check_run", "sha:" + SHA.lower())],
        ),
        ("check_run", "completed", {"check_run": {"id": 0}}, []),
        (
            "workflow_run",
            "requested",
            {"workflow_run": {"id": 9, "path": ".github/workflows/ci.yml", "workflow_id": 3}},
            [("run", "9"), ("dispatch", "ci.yml"), ("dispatch", "3")],
        ),
        ("workflow_run", "completed", {"workflow_run": {"id": 9, "path": "ci.yml"}}, [("run", "9")]),
        ("workflow_run", "requested", {"workflow_run": {}}, []),
        ("star", "created", {}, []),
    ],
)
def test_a_delivery_names_the_writes_it_may_echo(
    event: str, action: str | None, payload: dict[str, Any], expected: list[tuple[str, str]]
) -> None:
    found = keys_of(event, action, "dfx-org/agent", payload)
    assert [(family, key) for family, _repo, key in found] == expected
    # a node of GraphQL is keyed without its repository, every other key with it
    assert [repo for _family, repo, key in found] == [
        "" if key.startswith("node:") else "dfx-org/agent" for _f, key in expected
    ]


def test_a_delivery_without_a_repository_keys_its_writes_without_one() -> None:
    assert keys_of("push", None, None, {"ref": "refs/heads/x"}) == (("ref", "", "refs/heads/x"),)
    assert arrival_of("push", None, None, {"ref": "r"}, T0) == Arrival(None, T0, (("ref", "", "r"),))
    assert arrival_of("status", None, "dfx-org/agent", {}, T0) == Arrival("dfx-org", T0, ())


def echo() -> Echo:
    found = Echo(clock=lambda: T0)
    found.switch(True)
    return found


COMMENT_5 = Write(COMMENT, "dfx-org/agent", "#5")
KEY_5 = COMMENT_5.match


def heard(found: Echo, seconds: float, *keys: tuple[str, str, str], owner: str | None = "dfx-org") -> None:
    found.arrived(Arrival(owner, at(seconds), keys))


def test_off_nothing_is_recorded_and_no_line_is_written() -> None:
    found = Echo(clock=lambda: T0)
    assert found.started() is None
    found.record("dfx_app", COMMENT_5, T0)
    heard(found, 1, KEY_5)
    found.judge(at(1000), caught_up=True)
    assert (found.writes(), found.open_count(), found.lines()) == ({}, 0, [])
    found.switch(True)
    assert found.started() == T0
    found.record("dfx_app", COMMENT_5, T0)
    assert found.open_count() == 1
    found.switch(False)  # off drops the open writes and every figure
    found.switch(True)
    assert (found.writes(), found.open_count()) == ({}, 0)


def test_an_echo_within_the_bound_is_echoed_and_after_it_late() -> None:
    found = echo()
    found.record("merge_writer", COMMENT_5, T0)
    found.record("merge_writer", COMMENT_5, at(1))
    heard(found, 3, KEY_5)  # the oldest open write of the key first
    heard(found, 90, KEY_5)
    heard(found, 91, KEY_5)  # the second copy of a delivery finds none open
    assert found.writes() == {("merge_writer", COMMENT, ECHOED): 1, ("merge_writer", COMMENT, LATE): 1}
    assert found.open_count() == 0
    lines = found.lines()
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="2"}} 0' in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="5"}} 1' in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="120"}} 2' in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="+Inf"}} 2' in lines
    assert f'{SECONDS_NAME}_sum{{family="comment"}} 92.0' in lines
    assert f'{SECONDS_NAME}_count{{family="comment"}} 2' in lines
    # the bound itself is still on time, a moment after it is late
    edge = echo()
    edge.record("dfx_app", COMMENT_5, T0)
    edge.record("dfx_app", COMMENT_5, T0)
    heard(edge, github_echo.MISSING_SECONDS, KEY_5)
    heard(edge, github_echo.MISSING_SECONDS + 0.001, KEY_5)
    assert edge.writes() == {("dfx_app", COMMENT, ECHOED): 1, ("dfx_app", COMMENT, LATE): 1}


def test_a_delivery_stored_before_the_write_was_sent_echoes_nothing() -> None:
    found = echo()
    heard(found, -5, KEY_5)  # someone else's comment a moment before
    found.record("dfx_app", COMMENT_5, T0)
    assert found.open_count() == 1
    found.record("dfx_app", Write(COMMENT, "dfx-org/agent", "#6"), at(10))
    heard(found, 5, ("comment", "dfx-org/agent", "#6"))  # stored before that write was sent
    assert found.open_count() == 2
    assert found.writes() == {}


def test_a_delivery_relayed_before_its_write_was_answered_waits_for_it() -> None:
    found = echo()
    heard(found, 2, KEY_5)
    heard(found, 3, KEY_5)  # the newest delivery of a key waits
    found.record("dfx_app", COMMENT_5, T0)
    assert (found.writes(), found.open_count()) == ({("dfx_app", COMMENT, ECHOED): 1}, 0)
    assert f'{SECONDS_NAME}_sum{{family="comment"}} 3.0' in found.lines()
    found.record("dfx_app", COMMENT_5, at(1))  # the waiting key was used once
    assert found.open_count() == 1


def test_a_write_without_its_echo_is_missing_or_unhooked_on_the_relay_s_frontier() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.record("dfx_app", COMMENT_5, at(1))
    found.record("dfx_app", Write(COMMENT, "other-org/x", "#1"), at(2))
    found.record("dfx_app", Write("ready", None, "node:PR_1"), at(3))
    heard(found, 4, owner="dfx-org")
    found.judge(at(200), caught_up=False)  # the relay's frontier is the newest arrival: nothing is decided yet
    assert found.writes() == {}
    assert f'{OVERDUE_NAME}{{family="comment"}} 0' in found.lines()  # nor is anything overdue on it
    found.judge(at(100), caught_up=True)  # a caught-up pass moves the frontier: overdue, not decided
    lines = found.lines()
    assert f'{OVERDUE_NAME}{{family="comment"}} 3' in lines
    assert f'{OVERDUE_NAME}{{family="ready"}} 1' in lines
    found.judge(at(303), caught_up=True)  # the write at 3 s is still inside its window
    assert len(found.writes()) == 2
    found.judge(at(304), caught_up=True)
    assert found.writes() == {
        ("dfx_app", COMMENT, MISSING): 2,  # its owner sent a delivery: hooked
        ("dfx_app", COMMENT, UNHOOKED): 1,  # an owner heard of never
        ("dfx_app", "ready", MISSING): 1,  # a node names no owner: the hub writes only what it reads
    }
    assert found.open_count() == 0
    assert f'{OVERDUE_NAME}{{family="comment"}} 0' in found.lines()


def test_an_owner_heard_of_too_long_ago_is_unhooked() -> None:
    found = echo()
    heard(found, 0)
    later = github_echo.HOOKED_SECONDS + 10
    found.record("dfx_app", COMMENT_5, at(later))
    found.judge(at(later + 301), caught_up=True)
    assert found.writes() == {("dfx_app", COMMENT, UNHOOKED): 1}


def test_settled_writes_leave_the_front_and_a_frontier_needs_an_arrival_or_a_caught_up_pass() -> None:
    found = echo()
    found.judge(at(1), caught_up=False)  # no frontier yet: nothing to decide
    found.record("dfx_app", COMMENT_5, T0)
    found.record("dfx_app", Write(COMMENT, "dfx-org/agent", "#6"), at(1))
    heard(found, 2, KEY_5)
    found.judge(at(400), caught_up=True)
    assert found.writes() == {("dfx_app", COMMENT, ECHOED): 1, ("dfx_app", COMMENT, MISSING): 1}
    found.judge(at(10), caught_up=True)  # the frontier never moves back
    assert found.open_count() == 0


def test_a_write_that_expects_no_echo_counts_none() -> None:
    found = echo()
    for family in ("git", "queue", "other"):
        found.record("merge_writer", Write(family), T0)
    assert found.writes() == {("merge_writer", family, NONE): 1 for family in ("git", "queue", "other")}
    assert found.open_count() == 0


def test_the_bounds_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_echo, "MAX_OWNERS", 2)
    monkeypatch.setattr(github_echo, "MAX_EARLY", 2)
    found = Echo(clock=lambda: T0, max_open=2)
    found.switch(True)
    for n in range(3):
        found.record("dfx_app", Write(COMMENT, "dfx-org/agent", f"#{n}"), T0)
    assert (found.open_count(), found.dropped) == (2, 1)
    assert f"{DROPPED_NAME} 1" in found.lines()
    for n, owner in enumerate(("a", "b", "a", "c")):
        heard(found, n, ("status", f"{owner}/r", f"{n}"), owner=owner)
    # the oldest waiting delivery is forgotten first: the newest two still wait
    found.record("dfx_app", Write("status", "a/r", "2"), T0)
    assert found.writes() == {("dfx_app", "status", ECHOED): 1}
    found.record("dfx_app", Write("status", "b/r", "1"), T0)  # its delivery was forgotten, and two writes are open
    assert (found.open_count(), found.dropped) == (2, 2)
    found.judge(at(1000), caught_up=True)
    assert found.writes() == {("dfx_app", "status", ECHOED): 1, ("dfx_app", COMMENT, UNHOOKED): 2}
    # and so is the owner heard of longest ago: of `a`, `b`, `a`, `c` the two kept are `a` and `c`
    owners = echo()
    for n, owner in enumerate(("a", "b", "a", "c")):
        heard(owners, n, owner=owner)
    owners.record("dfx_app", Write("status", "a/r", "x"), at(10))
    owners.record("dfx_app", Write("status", "b/r", "y"), at(10))
    owners.judge(at(400), caught_up=True)
    assert owners.writes() == {("dfx_app", "status", MISSING): 1, ("dfx_app", "status", UNHOOKED): 1}


def test_waiting_deliveries_end_after_their_time() -> None:
    found = echo()
    found.arrived(None)  # a delivery the relay did not hand to the echo
    heard(found, 0, KEY_5, owner=None)  # one without a repository names no owner
    found.judge(at(github_echo.EARLY_SECONDS + 1), caught_up=True)
    found.record("dfx_app", COMMENT_5, at(-1))
    assert found.open_count() == 1


class Unread(httpx.SyncByteStream):
    def __iter__(self) -> Any:
        yield b"{}"


def request(method: str, path: str, content: bytes | None = b"") -> httpx.Request:
    if content is None:
        return httpx.Request(method, "https://api.github.test" + path, stream=Unread())
    return httpx.Request(method, "https://api.github.test" + path, content=content)


def test_an_answered_write_is_recorded_and_everything_else_is_left_alone() -> None:
    found = echo()
    ok = httpx.Response(201)
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), ok, None)  # the switch was off at the send
    found.sent("dfx_app", request("GET", REPO + "/pulls/5"), httpx.Response(200), T0)
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), httpx.Response(422), T0)
    found.sent("dfx_app", request("POST", "/graphql", body({"query": "query { x }"})), httpx.Response(200), T0)
    errors = httpx.Response(200, content=body({"errors": [{"message": "no"}]}))
    found.sent(
        "dfx_app", request("POST", "/graphql", body({"query": READY_QUERY, "variables": {"id": "P"}})), errors, T0
    )
    assert found.open_count() == 0
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), ok, T0)
    found.sent("dfx_app", request("POST", REPO + "/git/refs", None), ok, T0)  # a body not read: no ref known
    unread = httpx.Response(200, stream=Unread())
    found.sent(
        "dfx_app", request("POST", "/graphql", body({"query": READY_QUERY, "variables": {"id": "P"}})), unread, T0
    )
    no_errors = httpx.Response(200, content=body({"errors": [], "data": {}}))
    found.sent(
        "dfx_app", request("POST", "/graphql", body({"query": READY_QUERY, "variables": {"id": "Q"}})), no_errors, T0
    )
    assert found.open_count() == 3
    assert found.writes() == {("dfx_app", "other", NONE): 1}


def test_a_failure_of_the_measurement_never_reaches_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    found = echo()

    def broken(*_args: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(found, "record", broken)
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), httpx.Response(201), T0)
    assert found.open_count() == 0


def test_the_lines_name_every_figure() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.record("merge_writer", Write("git", "dfx-org/agent"), T0)
    heard(found, 0.5, KEY_5)
    found.record("dfx_app", Write("merge", "dfx-org/agent", "#5"), T0)
    found.judge(at(61), caught_up=True)
    lines = found.lines()
    assert lines[:4] == [
        f"# HELP {WRITES_NAME} The hub's own writes at GitHub by exit, family and the outcome of their echo"
        " (echoed, late, missing, unhooked, none; ADR-2032 S1b).",
        f"# TYPE {WRITES_NAME} counter",
        f'{WRITES_NAME}{{exit="dfx_app",family="comment",outcome="echoed"}} 1',
        f'{WRITES_NAME}{{exit="merge_writer",family="git",outcome="none"}} 1',
    ]
    assert f"# TYPE {SECONDS_NAME} histogram" in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="1"}} 1' in lines
    assert f'{OVERDUE_NAME}{{family="merge"}} 1' in lines
    assert len([line for line in lines if line.startswith(OVERDUE_NAME + "{")]) == len(github_echo.ECHOING)
    assert lines[-4:] == [
        f"{OPEN_NAME} 1",
        f"# HELP {DROPPED_NAME} Writes of the hub not matched because {github_echo.MAX_OPEN} were open (ADR-2032 S1b).",
        f"# TYPE {DROPPED_NAME} counter",
        f"{DROPPED_NAME} 0",
    ]


def test_the_process_has_one_echo_that_starts_off() -> None:
    assert isinstance(github_echo.ECHO, Echo)
    assert github_echo.ECHO.lines() == []
    assert abs((github_echo.Echo().clock() - datetime.now(UTC)).total_seconds()) < 60
