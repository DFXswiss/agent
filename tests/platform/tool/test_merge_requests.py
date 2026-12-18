"""Merge requests, merge grants and the merge freeze in the agent tool (ADR-1660, contracts/changes/
HUB-MERGE-REQUESTS.md, `agent_platform.mergerequests`) against hub doubles: the switch, the exact target a person
confirms from the hub's own row, a release base confirmed only on purpose, the hub's refusals (no grant, a stale head,
a duplicate, a replay with another target, a freeze), an outage of the hub, the request followed until it ended,
cancel, the decision history, grants and freeze, answers out of form, and that a session never asks for or grants a
merge. Nothing here talks to GitHub: every path the tool asks is one of the hub's `/v1/` routes."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import mergerequests, relay
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg, private_org

HEAD = "a" * 40
NEW_HEAD = "b" * 40
MERGED = "c" * 40
TIME = "2026-12-18T17:00:00.000Z"
PULL = "DFXswiss/agent#42"


def row(**changes: Any) -> dict[str, Any]:
    """The hub's row of the pull request (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, ADR-1137)."""
    found: dict[str, Any] = {
        "repo": "dfxswiss/agent",
        "number": 42,
        "state": "open",
        "draft": False,
        "base": "develop",
        "head": "feature/x",
        "head_sha": HEAD,
        "mergeable": "clean",
        "mergeable_current": True,
        "read_at": TIME,
    }
    return {**found, **changes}


def request(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "repo": "dfxswiss/agent",
        "number": 42,
        "base": "develop",
        "head_sha": HEAD,
        "actor_kind": "user",
        "actor_id": uuid7(),
        "origin": "api",
        "state": "queued",
        "reason": None,
        "cancel_requested": False,
        "created_at": TIME,
        "updated_at": TIME,
        "merge_sha": None,
    }
    return {**found, **changes}


def event(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "at": TIME,
        "state": "queued",
        "actor_kind": "user",
        "actor_id": uuid7(),
        "reason": None,
        "attempt": None,
    }
    return {**found, **changes}


def grant(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "person_id": uuid7(),
        "repo": "dfxswiss/agent",
        "base": "develop",
        "release": False,
        "until": None,
        "set_by": uuid7(),
        "set_at": TIME,
        "revoked_by": None,
        "revoked_at": None,
    }
    return {**found, **changes}


def bodies(hub: HubFake, method: str, suffix: str) -> list[Any]:
    found = [r for r in hub.requests if r.method == method and r.path.endswith(suffix)]
    return [json.loads(r.raw) if r.raw else None for r in found]


def serve(hub: HubFake, method: str, path: str, status: int, answer: Any) -> None:
    hub.hooks[(method, path)] = lambda body, request: (status, answer)


def conflict(reason: str, **detail: Any) -> dict[str, Any]:
    return {"error": "conflict", "detail": {"reason": reason, **detail}}


@pytest.fixture
def wg(hub: HubFake, account: User) -> str:
    hub.features = {"merge_requests": True}
    return default_wg(hub, account)


@pytest.fixture
def pull_path(hub: HubFake, account: User) -> str:
    return f"/v1/orgs/{private_org(hub, account)}/pulls/DFXswiss/agent/42"


def asked_paths(hub: HubFake) -> list[str]:
    return [r.path for r in hub.requests]


# --- the switch ---


def test_every_command_ends_while_the_switch_is_off(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    org = private_org(hub, account)
    for features in (None, {}, {"merge_requests": False}, {"merge_requests": "true"}):
        hub.features = features
        for argv in (
            ("merge", "target", PULL, "--wg", wg),
            ("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD),
            ("merge", "list", "--wg", wg),
            ("merge", "show", uuid7(), "--wg", wg),
            ("merge", "cancel", uuid7(), "--wg", wg),
            ("merge", "grants", "--wg", wg),
            ("merge", "grant-revoke", uuid7(), "--wg", wg),
            ("merge", "freeze", "--org", org),
        ):
            before = len(hub.requests)
            found = tool.run(*argv)[1]
            assert (found["error"], found["reason"]) == ("hub_refused", "merge_requests_off"), (features, argv)
            assert set(asked_paths(hub)[before:]) <= {"/v1/config"}


# --- the exact target and the request ---


def test_request_confirms_the_hubs_row_then_asks_the_hub(tool: Tool, hub: HubFake, wg: str, pull_path: str) -> None:
    stored = request()
    serve(hub, "GET", pull_path, 200, row())
    # ADR-1660 answers the request itself
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 201, stored)
    shown = tool.run("merge", "target", "https://github.com/DFXswiss/agent/pull/42", "--wg", wg)[1]
    assert shown["target"] == {
        "repo": "dfxswiss/agent",
        "number": 42,
        "base": "develop",
        "head_sha": HEAD,
        "state": "open",
        "draft": False,
        "read_at": TIME,
        "release": False,
    }
    found = tool.run("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD)[1]
    assert (found["ok"], found["request"]) == (True, stored)
    [sent] = bodies(hub, "POST", "/merge-requests")
    assert sent == {
        "repo": "dfxswiss/agent",
        "number": 42,
        "base": "develop",
        "head_sha": HEAD,
        "idempotency_key": found["idempotency_key"],
    }
    # nothing but the hub's routes was asked
    assert all(path.startswith("/v1/") for path in asked_paths(hub))


def test_a_repetition_with_its_key_sends_the_same_key(tool: Tool, hub: HubFake, wg: str, pull_path: str) -> None:
    stored = request()
    serve(hub, "GET", pull_path, 200, row())
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 200, {"request": stored})
    argv = ("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD, "--key", "replay-0001")
    assert tool.run(*argv)[1]["request"] == tool.run(*argv)[1]["request"] == stored
    assert [body["idempotency_key"] for body in bodies(hub, "POST", "/merge-requests")] == ["replay-0001"] * 2
    for key in ("short", "x" * 65, "white space!"):
        found = tool.run("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD, "--key", key)[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", "key")
    # the hub answered another target than the one confirmed: never taken as this request
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 200, {"request": request(head_sha=NEW_HEAD)})
    assert tool.run(*argv)[1]["reason"] == "response_invalid"


@pytest.mark.parametrize(
    "case",
    [("develop", NEW_HEAD, "stale_head"), ("next", HEAD, "base_mismatch"), ("Develop", HEAD, "base_mismatch")],
)
def test_a_stale_or_other_target_is_never_asked(
    tool: Tool, hub: HubFake, wg: str, pull_path: str, case: tuple[str, str, str]
) -> None:
    typed_base, typed_head, reason = case
    serve(hub, "GET", pull_path, 200, row())
    argv = ("merge", "request", PULL, "--wg", wg, "--base", typed_base, "--head", typed_head)
    found = tool.run(*argv)[1]
    assert (found["error"], found["reason"], found["base"], found["head_sha"]) == (
        "hub_refused",
        reason,
        "develop",
        HEAD,
    )
    assert bodies(hub, "POST", "/merge-requests") == []


def test_an_ended_pull_request_or_one_the_hub_does_not_keep_is_never_asked(
    tool: Tool, hub: HubFake, wg: str, pull_path: str
) -> None:
    argv = ("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD)
    for state in ("merged", "closed"):
        serve(hub, "GET", pull_path, 200, row(state=state))
        assert tool.run(*argv)[1]["reason"] == "not_open"
    serve(hub, "GET", pull_path, 404, {"error": "not_found"})
    found = tool.run(*argv)[1]
    assert (found["error"], found["hub_error"], found["reason"]) == ("hub_refused", "not_found", "not_kept")
    assert bodies(hub, "POST", "/merge-requests") == []


def test_head_and_base_must_be_whole(tool: Tool, hub: HubFake, wg: str) -> None:
    for base, head, reason in (
        ("develop", HEAD[:12], "head"),
        ("develop", HEAD.upper(), "head"),
        ("a b", HEAD, "base"),
    ):
        found = tool.run("merge", "request", PULL, "--wg", wg, "--base", base, "--head", head)[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", reason)
    assert not [path for path in asked_paths(hub) if "pulls" in path or "merge" in path]


def test_a_release_base_is_asked_only_when_confirmed(tool: Tool, hub: HubFake, wg: str, pull_path: str) -> None:
    release_path = pull_path.replace("/42", "/7")
    serve(hub, "GET", release_path, 200, row(number=7, base="staging", head="develop"))
    argv: tuple[str, ...] = ("merge", "request", "DFXswiss/agent#7", "--wg", wg, "--base", "staging", "--head", HEAD)
    found = tool.run(*argv)[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", "release_unconfirmed")
    stored = request(number=7, base="staging")
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 201, {"request": stored})
    assert tool.run(*argv, "--release")[1]["request"] == stored
    # --release on another base is a mistake, never a silent request
    found = tool.run("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD, "--release")[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", "release_mismatch")
    assert len(bodies(hub, "POST", "/merge-requests")) == 1


def test_refusals_of_the_hub_in_the_tools_words(tool: Tool, hub: HubFake, wg: str, pull_path: str) -> None:
    path = f"/v1/workgroups/{wg}/merge-requests"
    serve(hub, "GET", pull_path, 200, row())
    argv = ("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD)
    for reason in ("stale_head", "base_mismatch", "not_open", "frozen", "idempotency_mismatch"):
        serve(hub, "POST", path, 409, conflict(reason))
        found = tool.run(*argv)[1]
        assert (found["error"], found["hub_error"], found["reason"]) == ("hub_refused", "conflict", reason)
    live = uuid7()
    serve(hub, "POST", path, 409, conflict("duplicate", request_id=live))
    assert tool.run(*argv)[1]["request_id"] == live
    serve(hub, "POST", path, 409, conflict("duplicate", request_id="x"))
    assert "request_id" not in tool.run(*argv)[1]
    # no grant, or a grant revoked between the read and the write
    serve(hub, "POST", path, 403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    found = tool.run(*argv)[1]
    assert (found["hub_error"], found["reason"]) == ("forbidden", "no_grant")
    for code, status in (("mode_needs_instruction", 403), ("forbidden", 403), ("not_found", 404)):
        serve(hub, "POST", path, status, {"error": code})
        found = tool.run(*argv)[1]
        assert (found["error"], found["hub_error"]) == ("hub_refused", code)
        assert "reason" not in found
    serve(hub, "POST", path, 409, conflict("unknown_reason"))
    assert "reason" not in tool.run(*argv)[1]


def test_an_outage_of_the_hub_is_named_and_nothing_is_assumed(
    tool: Tool, hub: HubFake, wg: str, pull_path: str
) -> None:
    serve(hub, "GET", pull_path, 503, {"error": "unavailable"})
    found = tool.run("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD)[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "unavailable")
    assert bodies(hub, "POST", "/merge-requests") == []


# --- list, show, follow, cancel ---


def test_list_and_show_with_the_decision_history(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}/merge-requests"
    automatic = request(actor_kind="hub", actor_id=None, origin="merge_order", state="running")
    mine = request(state="refused", reason="assessment_failed", extra_field="kept")
    serve(hub, "GET", base, 200, {"requests": [automatic, mine], "cut": True})
    assert tool.run("merge", "list", "--wg", wg)[1] == {
        "ok": True,
        "wg_id": wg,
        "requests": [automatic, mine],
        "cut": True,
    }
    history = [
        event(),
        event(state="running", actor_kind="hub", actor_id=None, attempt=1),
        event(state="refused", actor_kind="hub", actor_id=None, reason="assessment_failed", attempt=1),
    ]
    serve(hub, "GET", f"{base}/{mine['id']}", 200, {"request": mine, "history": history})
    assert tool.run("merge", "show", mine["id"], "--wg", wg)[1] == {
        "ok": True,
        "wg_id": wg,
        "request": mine,
        "history": history,
    }


def test_follow_reads_the_hub_until_the_request_ended(
    tool: Tool, hub: HubFake, wg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = request()
    answers = iter(
        [
            first,
            first,
            {**first, "state": "running"},
            {**first, "state": "merged", "merge_sha": MERGED},
        ]
    )
    hub.hooks[("GET", f"/v1/workgroups/{wg}/merge-requests/{first['id']}")] = lambda body, request: (
        200,
        {"request": next(answers), "history": []},
    )
    waits: list[float] = []
    monkeypatch.setattr(mergerequests, "SLEEP", waits.append)
    found = tool.run("merge", "show", first["id"], "--wg", wg, "--follow")[1]
    assert (found["followed"], found["ended"]) == (["queued", "running", "merged"], True)
    assert found["request"]["merge_sha"] == MERGED
    assert waits == [mergerequests.FOLLOW_SECONDS] * 3
    assert all(path.startswith("/v1/") for path in asked_paths(hub))


def test_follow_ends_at_its_timeout_while_the_request_waits(
    tool: Tool, hub: HubFake, wg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = request(reason="executor_unavailable")
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-requests/{waiting['id']}", 200, {"request": waiting, "history": []})
    now = [0.0]
    monkeypatch.setattr(mergerequests, "CLOCK", lambda: now[0])
    monkeypatch.setattr(mergerequests, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds))
    found = tool.run("merge", "show", waiting["id"], "--wg", wg, "--follow", "--timeout", "12")[1]
    assert (found["ended"], found["followed"], found["request"]["reason"]) == (
        False,
        ["queued"],
        "executor_unavailable",
    )
    for argv in (("--timeout", "5"), ("--follow", "--timeout", "0"), ("--follow", "--timeout", "3601")):
        assert tool.run("merge", "show", waiting["id"], "--wg", wg, *argv)[1]["error"] == "invalid_argument"


def test_show_on_a_hub_without_the_route_of_one_request(tool: Tool, hub: HubFake, wg: str) -> None:
    # ADR-1660 as first built has no route of one request: the request comes from the list, without a history
    mine = request(state="refused", reason="stale_head")
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-requests", 200, {"requests": [request(), mine], "cut": False})
    found = tool.run("merge", "show", mine["id"], "--wg", wg)[1]
    assert (found["request"], found["history"]) == (mine, None)
    found = tool.run("merge", "show", uuid7(), "--wg", wg)[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "not_found")


def test_cancel(tool: Tool, hub: HubFake, wg: str) -> None:
    running = request(state="running", cancel_requested=True)
    path = f"/v1/workgroups/{wg}/merge-requests/{running['id']}/cancel"
    # ADR-1660 answers the request itself
    serve(hub, "POST", path, 200, running)
    assert tool.run("merge", "cancel", running["id"], "--wg", wg)[1]["request"] == running
    assert bodies(hub, "POST", "/cancel") == [{}]
    serve(hub, "POST", path, 403, {"error": "forbidden"})
    assert tool.run("merge", "cancel", running["id"], "--wg", wg)[1]["hub_error"] == "forbidden"
    assert tool.run("merge", "cancel", "x", "--wg", wg)[1]["error"] == "invalid_argument"


# --- answers out of form ---


def test_malformed_answers_are_refused(tool: Tool, hub: HubFake, wg: str, pull_path: str) -> None:
    base = f"/v1/workgroups/{wg}/merge-requests"
    bad: Any
    for bad in (row(base=None), row(head_sha="x"), row(read_at="yesterday")):
        serve(hub, "GET", pull_path, 200, bad)
        assert tool.run("merge", "target", PULL, "--wg", wg)[1]["reason"] == "response_invalid", bad
    for bad in (
        request(state="done"),
        request(merge_sha=MERGED),  # only a merged request names its commit
        request(actor_kind="hub"),  # the hub's request names no person
        request(actor_id=None),  # a person's request names its person
        request(origin="github"),
        request(reason="Free Text"),
        request(head_sha="a" * 39),
        request(cancel_requested="no"),
        "x",
    ):
        serve(hub, "GET", base, 200, {"requests": [bad], "cut": False})
        assert tool.run("merge", "list", "--wg", wg)[1]["reason"] == "response_invalid", bad
    for bad in ({"requests": []}, {"requests": "x", "cut": False}, {"requests": [], "cut": 1}):
        serve(hub, "GET", base, 200, bad)
        assert tool.run("merge", "list", "--wg", wg)[1]["reason"] == "response_invalid", bad
    mine = request()
    for bad in (
        {"request": mine, "history": "x"},
        {"request": request(), "history": []},  # another request than the one asked
        {"request": mine, "history": [event(state="merged_on_github")]},
        {"request": mine, "history": [event(actor_kind="hub")]},
    ):
        serve(hub, "GET", f"{base}/{mine['id']}", 200, bad)
        assert tool.run("merge", "show", mine["id"], "--wg", wg)[1]["reason"] == "response_invalid", bad


# --- grants and the freeze ---


def test_grants_are_listed_set_and_revoked(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    path = f"/v1/workgroups/{wg}/merge-grants"
    given = grant()
    revoked = {**given, "revoked_by": account.id, "revoked_at": TIME}
    serve(hub, "GET", path, 200, {"grants": [given], "cut": False})
    assert tool.run("merge", "grants", "--wg", wg)[1] == {"ok": True, "wg_id": wg, "grants": [given], "cut": False}
    serve(hub, "POST", path, 201, {"grant": given})
    person = given["person_id"]
    argv = ("merge", "grant-set", "--wg", wg, "--person", person, "--repo", "DFXswiss/agent")
    assert tool.run(*argv, "--base", "develop")[1]["grant"] == given
    serve(hub, "POST", path, 201, {"grant": grant(base="main", release=True)})
    tool.run(*argv, "--base", "main", "--release", "--until", TIME)
    assert bodies(hub, "POST", "/merge-grants") == [
        {"person_id": person, "repo": "dfxswiss/agent", "base": "develop", "release": False},
        {"person_id": person, "repo": "dfxswiss/agent", "base": "main", "release": True, "until": TIME},
    ]
    serve(hub, "POST", f"{path}/{given['id']}/revoke", 200, {"grant": revoked})
    assert tool.run("merge", "grant-revoke", given["id"], "--wg", wg)[1]["grant"] == revoked


def test_grant_refusals(tool: Tool, hub: HubFake, wg: str) -> None:
    path = f"/v1/workgroups/{wg}/merge-grants"
    person = uuid7()
    argv = ("merge", "grant-set", "--wg", wg, "--repo", "DFXswiss/agent")
    for extra, reason in (
        (("--person", "x", "--base", "develop"), "person"),
        (("--person", person, "--base", "main"), "release_unconfirmed"),
        (("--person", person, "--base", "develop", "--release"), "release_mismatch"),
        (("--person", person, "--base", "develop", "--until", "tomorrow"), "until"),
    ):
        found = tool.run(*argv, *extra)[1]
        assert (found["error"], found.get("reason")) == ("invalid_argument", reason), extra
    assert bodies(hub, "POST", "/merge-grants") == []
    # a person without the right is refused by the hub, whatever else the person may do
    serve(hub, "POST", path, 403, {"error": "forbidden"})
    found = tool.run(*argv, "--person", person, "--base", "develop")[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "forbidden")
    bad: Any
    for bad in (
        {"grants": [grant(release=True)], "cut": False},  # a release grant names only a release base
        {"grants": [grant(base="main")], "cut": False},  # and a release base only a release grant
        {"grants": [grant(revoked_by=uuid7())], "cut": False},
        {"grants": [grant(person_id=None)], "cut": False},
        {"grants": []},
    ):
        serve(hub, "GET", path, 200, bad)
        assert tool.run("merge", "grants", "--wg", wg)[1]["reason"] == "response_invalid", bad


def test_freeze_is_shown_and_set(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    org = private_org(hub, account)
    path = f"/v1/orgs/{org}/merge-freeze"
    thawed = {"frozen": False, "reason": None, "set_by": None, "set_at": None}
    frozen = {"frozen": True, "reason": "incident", "set_by": account.id, "set_at": TIME}
    serve(hub, "GET", path, 200, thawed)
    assert tool.run("merge", "freeze", "--org", org)[1]["freeze"] == thawed
    serve(hub, "PUT", path, 200, frozen)
    assert tool.run("merge", "freeze", "--org", org, "--on", "--reason", "incident")[1]["freeze"] == frozen
    assert bodies(hub, "PUT", "/merge-freeze") == [{"frozen": True, "reason": "incident"}]
    assert tool.run("merge", "freeze", "--org", org, "--reason", "why")[1]["error"] == "invalid_argument"
    assert tool.run("merge", "freeze", "--org", org, "--on", "--reason", "x" * 201)[1]["error"] == "invalid_argument"
    serve(hub, "GET", path, 200, {"frozen": "yes"})
    assert tool.run("merge", "freeze", "--org", org)[1]["reason"] == "response_invalid"


# --- a session never asks for a merge ---


def test_a_session_never_asks_for_or_grants_a_merge() -> None:
    wg, org = uuid7(), uuid7()
    for argv in (
        ["merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD],
        ["merge", "grant-set", "--wg", wg, "--person", uuid7(), "--repo", "DFXswiss/agent", "--base", "develop"],
        ["merge", "grant-revoke", uuid7(), "--wg", wg],
        ["merge", "freeze", "--org", org, "--on"],
        ["merge", "freeze", "--org", org, "--off"],
    ):
        assert relay.refused_in_session(argv) is True, argv
    for argv in (
        ["merge", "target", PULL, "--wg", wg],
        ["merge", "list", "--wg", wg],
        ["merge", "show", uuid7(), "--wg", wg, "--follow"],
        ["merge", "cancel", uuid7(), "--wg", wg],
        ["merge", "grants", "--wg", wg],
        ["merge", "freeze", "--org", org],
    ):
        assert relay.refused_in_session(argv) is False, argv
