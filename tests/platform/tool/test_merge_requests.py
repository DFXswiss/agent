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
from agent_platform.errors import NEXT_FOR_REASON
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


def audit_row(target: str, *, at: str = TIME, actor: str | None = None, **detail: Any) -> dict[str, Any]:
    """An audit row `pr.merge_request` (contracts/audit/pr.merge_request.json): a person's when `actor` is given, else
    the hub's."""
    found = {"event": "queued", "origin": "api", "state": "queued", "reason": None, "attempts": 0}
    return {
        "seq": 1,
        "at": at,
        "actor_id": actor,
        "actor_kind": "user" if actor is not None else "hub",
        "action": "pr.merge_request",
        "result": "ok",
        "target_kind": "merge_request",
        "target_id": target,
        "detail": {**found, **detail},
    }


def as_event(row: dict[str, Any]) -> dict[str, Any]:
    """What the tool makes of an audit row."""
    detail = row["detail"]
    return {
        "at": row["at"],
        "event": detail["event"],
        "state": detail["state"],
        "origin": detail["origin"],
        "reason": detail["reason"],
        "attempts": detail["attempts"],
        "actor_kind": row["actor_kind"],
        "actor_id": row["actor_id"],
    }


def serve_audit(hub: HubFake, account: User, status: int, answer: Any) -> None:
    hub.hooks[("GET", f"/v1/orgs/{private_org(hub, account)}/audit")] = lambda body, request: (status, answer)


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
            ("merge", "managers", "--org", org),
            ("merge", "manager-set", "--org", org, "--person", uuid7()),
            ("merge", "manager-end", uuid7(), "--org", org),
        ):
            before = len(hub.requests)
            found = tool.run(*argv)[1]
            assert (found["error"], found["reason"]) == ("hub_refused", "merge_requests_off"), (features, argv)
            # its own next step, not the general text of a refusal
            assert found["next"] == NEXT_FOR_REASON[("hub_refused", "merge_requests_off")]
            assert "switched off" in found["next"]
            # nothing of merges is asked: only the switch (and the tool's own account reads, such as /v1/agent/me)
            asked = asked_paths(hub)[before:]
            assert "/v1/config" in asked
            assert not [p for p in asked if "merge" in p or "/pulls/" in p or p.endswith("/audit")], asked


# --- the exact target and the request ---


def test_request_confirms_the_hubs_row_then_asks_the_hub(tool: Tool, hub: HubFake, wg: str, pull_path: str) -> None:
    stored = request()
    serve(hub, "GET", pull_path, 200, row())
    # ADR-1660 answers the request itself
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 200, stored)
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
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 200, stored)
    argv = ("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD, "--key", "replay-0001")
    assert tool.run(*argv)[1]["request"] == tool.run(*argv)[1]["request"] == stored
    assert [body["idempotency_key"] for body in bodies(hub, "POST", "/merge-requests")] == ["replay-0001"] * 2
    for key in ("short", "x" * 65, "white space!"):
        found = tool.run("merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD, "--key", key)[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", "key")
    # the hub answered another target than the one confirmed: never taken as this request
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 200, request(head_sha=NEW_HEAD))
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
    # a wrapped answer is read as well (the one wrapped case of a request)
    serve(hub, "POST", f"/v1/workgroups/{wg}/merge-requests", 200, {"request": stored})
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
    serve(hub, "POST", path, 409, conflict("duplicate"))
    found = tool.run(*argv)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "duplicate")
    assert "request_id" not in found  # the hub names no live request (ADR-1660 section 2)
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


def test_list_and_show_with_the_decision_history(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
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
    # the audit names every transition; the newest first as the hub serves it, the history oldest first
    rows = [
        audit_row(
            mine["id"], at="2026-12-18T17:00:03.000Z", event="refused", state="refused", reason="assessment_failed"
        ),
        audit_row(
            automatic["id"], at="2026-12-18T17:00:02.000Z", event="claimed", state="running", origin="merge_order"
        ),
        audit_row(mine["id"], at="2026-12-18T17:00:02.000Z", event="claimed", state="running", attempts=1),
        audit_row(mine["id"], at="2026-12-18T17:00:01.000Z", actor=account.id),
    ]
    serve_audit(hub, account, 200, {"rows": rows})
    found = tool.run("merge", "show", mine["id"], "--wg", wg)[1]
    assert found == {
        "ok": True,
        "wg_id": wg,
        "request": mine,
        "history": [as_event(rows[3]), as_event(rows[2]), as_event(rows[0])],
        "history_cut": False,
    }
    audit = next(r for r in hub.requests if r.path.endswith("/audit"))
    # the hub filters the audit to the request itself (`target`), from its creation on
    assert audit.query == {
        "action": "pr.merge_request",
        "wg": wg,
        "target": mine["id"],
        "from": TIME,
        "limit": "200",
    }
    # nothing but the hub's routes was asked
    assert all(path.startswith("/v1/") for path in asked_paths(hub))


def test_the_history_follows_the_pages_of_the_audit_and_says_when_it_is_cut(
    tool: Tool, hub: HubFake, account: User, wg: str
) -> None:
    mine = request(state="merged", merge_sha=MERGED)
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-requests", 200, {"requests": [mine], "cut": False})
    pages = {
        None: {"rows": [audit_row(mine["id"], event="merged", state="merged")], "next_before": "p2"},
        "p2": {"rows": [audit_row(uuid7())], "next_before": "p3"},
        "p3": {"rows": [audit_row(mine["id"], at="2026-12-18T16:59:00.000Z")], "next_before": None},
    }
    hub.hooks[("GET", f"/v1/orgs/{private_org(hub, account)}/audit")] = lambda body, request: (
        200,
        pages[request.query.get("before")],
    )
    found = tool.run("merge", "show", mine["id"], "--wg", wg)[1]
    assert [item["state"] for item in found["history"]] == ["queued", "merged"]
    assert found["history_cut"] is False
    # more pages than a history reads: the older transitions are said to be left out
    endless = {"rows": [audit_row(mine["id"], event="merged", state="merged")], "next_before": "more"}
    serve_audit(hub, account, 200, endless)
    found = tool.run("merge", "show", mine["id"], "--wg", wg)[1]
    assert found["history_cut"] is True
    asked = [r for r in hub.requests if r.path.endswith("/audit")]
    assert len(asked) == 3 + mergerequests.HISTORY_PAGES
    for bad in ({"rows": [], "next_before": 1}, {"rows": [], "next_before": ""}):
        serve_audit(hub, account, 200, bad)
        assert tool.run("merge", "show", mine["id"], "--wg", wg)[1]["reason"] == "response_invalid", bad


def test_show_without_the_right_of_the_audit_keeps_the_request(
    tool: Tool, hub: HubFake, account: User, wg: str
) -> None:
    # with the pull request it waits behind, as the hub names it
    behind = {"number": 7, "since": TIME, "waits_since": TIME, "turn_by": TIME}
    mine = request(reason="base_place", waits_behind=behind)
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-requests", 200, {"requests": [mine], "cut": False})
    serve_audit(hub, account, 403, {"error": "forbidden"})
    found = tool.run("merge", "show", mine["id"], "--wg", wg)[1]
    assert (found["request"], found["history"], found["history_refused"]) == (mine, None, "forbidden")
    # any other failure of the audit is the command's failure
    serve_audit(hub, account, 503, {"error": "unavailable"})
    assert tool.run("merge", "show", mine["id"], "--wg", wg)[1]["hub_error"] == "unavailable"
    # a request the workgroup does not list
    found = tool.run("merge", "show", uuid7(), "--wg", wg)[1]
    assert (found["error"], found["hub_error"], found["reason"]) == ("hub_refused", "not_found", "request_not_listed")
    for argv in (("x", "--wg", wg), (mine["id"], "--wg", "x")):
        assert tool.run("merge", "show", *argv)[1]["error"] == "invalid_argument", argv


def test_follow_reads_the_hub_until_the_request_ended(
    tool: Tool, hub: HubFake, account: User, wg: str, monkeypatch: pytest.MonkeyPatch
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
    hub.hooks[("GET", f"/v1/workgroups/{wg}/merge-requests")] = lambda body, request: (
        200,
        {"requests": [next(answers)], "cut": False},
    )
    serve_audit(hub, account, 200, {"rows": [audit_row(first["id"], event="merged", state="merged", attempts=1)]})
    waits: list[float] = []
    monkeypatch.setattr(mergerequests, "SLEEP", waits.append)
    found = tool.run("merge", "show", first["id"], "--wg", wg, "--follow")[1]
    assert (found["followed"], found["ended"]) == (["queued", "running", "merged"], True)
    assert found["request"]["merge_sha"] == MERGED
    assert [item["event"] for item in found["history"]] == ["merged"]
    assert waits == [mergerequests.FOLLOW_SECONDS] * 3
    # the history is read once, when following ended
    assert len([r for r in hub.requests if r.path.endswith("/audit")]) == 1
    assert all(path.startswith("/v1/") for path in asked_paths(hub))


def test_follow_ends_at_its_timeout_while_the_request_waits(
    tool: Tool, hub: HubFake, account: User, wg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = request(reason="lease_expired")
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-requests", 200, {"requests": [waiting], "cut": False})
    serve_audit(hub, account, 403, {"error": "forbidden"})
    now = [0.0]
    monkeypatch.setattr(mergerequests, "CLOCK", lambda: now[0])
    monkeypatch.setattr(mergerequests, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds))
    found = tool.run("merge", "show", waiting["id"], "--wg", wg, "--follow", "--timeout", "12")[1]
    assert (found["ended"], found["followed"], found["request"]["reason"]) == (
        False,
        ["queued"],
        "lease_expired",
    )
    assert (found["history"], found["history_refused"]) == (None, "forbidden")
    for argv in (("--timeout", "5"), ("--follow", "--timeout", "0"), ("--follow", "--timeout", "3601")):
        assert tool.run("merge", "show", waiting["id"], "--wg", wg, *argv)[1]["error"] == "invalid_argument"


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
    assert tool.run("merge", "list", "--wg", "x")[1]["error"] == "invalid_argument"


# --- answers out of form ---


def test_malformed_answers_are_refused(tool: Tool, hub: HubFake, account: User, wg: str, pull_path: str) -> None:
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
        request(reason="base_place", waits_behind={"number": 7}),  # without its times
        "x",
    ):
        serve(hub, "GET", base, 200, {"requests": [bad], "cut": False})
        assert tool.run("merge", "list", "--wg", wg)[1]["reason"] == "response_invalid", bad
    for bad in ({"requests": []}, {"requests": "x", "cut": False}, {"requests": [], "cut": 1}):
        serve(hub, "GET", base, 200, bad)
        assert tool.run("merge", "list", "--wg", wg)[1]["reason"] == "response_invalid", bad
    mine = request()
    serve(hub, "GET", base, 200, {"requests": [mine], "cut": False})
    good = audit_row(mine["id"])
    for bad in (
        {"rows": "x"},
        {"rows": [{**good, "detail": "x"}]},
        {"rows": [{**good, "action": "pr.merged"}]},
        {"rows": [{**good, "actor_kind": "user", "actor_id": None}]},  # a person's row names the person
        {"rows": [{**good, "actor_id": "x"}]},
        {"rows": [audit_row(mine["id"], state="merged_on_github")]},
        {"rows": [audit_row(mine["id"], origin="github")]},
        {"rows": [audit_row(mine["id"], event="Free Text")]},
        {"rows": [audit_row(mine["id"], reason="Free Text")]},
        {"rows": [audit_row(mine["id"], attempts=True)]},
        {"rows": [audit_row(mine["id"], attempts=-1)]},
        {"rows": [audit_row(mine["id"], at="today")]},
    ):
        serve_audit(hub, account, 200, bad)
        assert tool.run("merge", "show", mine["id"], "--wg", wg)[1]["reason"] == "response_invalid", bad


# --- grants and the freeze ---


def test_grants_are_listed_set_and_revoked(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    path = f"/v1/workgroups/{wg}/merge-grants"
    given = grant()
    revoked = {**given, "revoked_by": account.id, "revoked_at": TIME}
    serve(hub, "GET", path, 200, {"grants": [given], "cut": False})
    assert tool.run("merge", "grants", "--wg", wg)[1] == {"ok": True, "wg_id": wg, "grants": [given], "cut": False}
    # the hub says whether the caller manages them; the tool passes it on and decides nothing itself
    serve(hub, "GET", path, 200, {"grants": [given], "cut": False, "can_manage": True})
    assert tool.run("merge", "grants", "--wg", wg)[1]["can_manage"] is True
    serve(hub, "POST", path, 200, given)  # the hub answers the grant itself
    person = given["person_id"]
    argv = ("merge", "grant-set", "--wg", wg, "--person", person, "--repo", "DFXswiss/agent")
    assert tool.run(*argv, "--base", "develop")[1]["grant"] == given
    serve(hub, "POST", path, 200, {"grant": grant(base="main", release=True)})  # a wrapped answer is read too
    tool.run(*argv, "--base", "main", "--release", "--until", TIME)
    assert bodies(hub, "POST", "/merge-grants") == [
        {"person_id": person, "repo": "dfxswiss/agent", "base": "develop", "release": False},
        {"person_id": person, "repo": "dfxswiss/agent", "base": "main", "release": True, "until": TIME},
    ]
    serve(hub, "POST", f"{path}/{given['id']}/revoke", 200, revoked)
    assert tool.run("merge", "grant-revoke", given["id"], "--wg", wg)[1]["grant"] == revoked
    # a release base in another case is a release base, as the hub compares it
    cased = grant(base="Main", release=True)
    serve(hub, "POST", path, 200, cased)
    assert tool.run(*argv, "--base", "Main", "--release")[1]["grant"] == cased
    assert bodies(hub, "POST", "/merge-grants")[-1]["release"] is True
    assert tool.run(*argv, "--base", "Main")[1]["reason"] == "release_unconfirmed"


def test_grant_refusals(tool: Tool, hub: HubFake, wg: str) -> None:
    path = f"/v1/workgroups/{wg}/merge-grants"
    person = uuid7()
    argv = ("merge", "grant-set", "--wg", wg, "--repo", "DFXswiss/agent")
    for extra, reason in (
        (("--person", "x", "--base", "develop"), "person"),
        (("--person", person, "--base", "main"), "release_unconfirmed"),
        (("--person", person, "--base", "develop", "--release"), "release_mismatch"),
        (("--person", person, "--base", "develop", "--until", "tomorrow"), "until"),
        (("--person", person, "--base", "dev elop"), "base"),
    ):
        found = tool.run(*argv, *extra)[1]
        assert (found["error"], found.get("reason")) == ("invalid_argument", reason), extra
    bad_repo = ("merge", "grant-set", "--wg", wg, "--repo", "no repo", "--person", person, "--base", "develop")
    assert tool.run(*bad_repo)[1]["reason"] == "repo"
    assert tool.run("merge", "grant-revoke", "x", "--wg", wg)[1]["reason"] == "grant"
    assert bodies(hub, "POST", "/merge-grants") == []
    # a person without the right is refused by the hub, whatever else the person may do
    serve(hub, "POST", path, 403, {"error": "forbidden"})
    found = tool.run(*argv, "--person", person, "--base", "develop")[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "forbidden")
    # the dedicated right: only a merge manager sets grants, and the hub names it
    serve(hub, "POST", path, 403, {"error": "forbidden", "detail": {"reason": "not_merge_manager"}})
    found = tool.run(*argv, "--person", person, "--base", "develop")[1]
    assert (found["error"], found["hub_error"], found["reason"]) == ("hub_refused", "forbidden", "not_merge_manager")
    bad: Any
    for bad in (
        {"grants": [grant(release=True)], "cut": False},  # a release grant names only a release base
        {"grants": [grant(base="main")], "cut": False},  # and a release base only a release grant
        {"grants": [grant(revoked_by=uuid7())], "cut": False},
        {"grants": [grant(person_id=None)], "cut": False},
        {"grants": [grant(until="soon")], "cut": False},
        {"grants": [grant(revoked_by=uuid7(), revoked_at="later")], "cut": False},
        {"grants": ["x"], "cut": False},
        {"grants": []},
        {"grants": [], "cut": False, "can_manage": "yes"},
    ):
        serve(hub, "GET", path, 200, bad)
        assert tool.run("merge", "grants", "--wg", wg)[1]["reason"] == "response_invalid", bad


def test_freeze_is_shown_and_set(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    org = private_org(hub, account)
    path = f"/v1/orgs/{org}/merge-freeze"
    thawed = {"frozen": False, "set_by": None, "set_at": None}
    frozen = {"frozen": True, "set_by": account.id, "set_at": TIME}
    serve(hub, "GET", path, 200, thawed)
    assert tool.run("merge", "freeze", "--org", org)[1]["freeze"] == thawed
    serve(hub, "PUT", path, 200, frozen)
    assert tool.run("merge", "freeze", "--org", org, "--on")[1]["freeze"] == frozen
    assert bodies(hub, "PUT", "/merge-freeze") == [{"frozen": True}]  # the freeze holds no text
    serve(hub, "PUT", path, 200, thawed)
    assert tool.run("merge", "freeze", "--org", org, "--off")[1]["freeze"] == thawed
    assert bodies(hub, "PUT", "/merge-freeze")[-1] == {"frozen": False}
    assert tool.run("merge", "freeze", "--org", "x")[1]["reason"] == "org"
    serve(hub, "GET", path, 200, {**thawed, "can_manage": False})
    assert tool.run("merge", "freeze", "--org", org)[1]["freeze"]["can_manage"] is False
    serve(hub, "PUT", path, 403, {"error": "forbidden", "detail": {"reason": "not_merge_manager"}})
    assert tool.run("merge", "freeze", "--org", org, "--on")[1]["reason"] == "not_merge_manager"
    for bad in (
        {"frozen": "yes"},
        {"frozen": True, "set_by": "x", "set_at": None},
        {"frozen": True, "set_by": None, "set_at": "now"},
        {"frozen": True, "set_by": None, "set_at": None, "can_manage": 1},
    ):
        serve(hub, "GET", path, 200, bad)
        assert tool.run("merge", "freeze", "--org", org)[1]["reason"] == "response_invalid", bad


def manager(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "person_id": uuid7(),
        "set_by": uuid7(),
        "set_at": TIME,
        "ended_by": None,
        "ended_at": None,
    }
    return {**found, **changes}


def test_merge_managers_are_listed_set_and_ended(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    org = private_org(hub, account)
    path = f"/v1/orgs/{org}/merge-managers"
    live = manager()
    ended = {**live, "ended_by": account.id, "ended_at": TIME}
    serve(hub, "GET", path, 200, {"managers": [live], "cut": False, "can_manage": False})
    assert tool.run("merge", "managers", "--org", org)[1] == {
        "ok": True,
        "org_id": org,
        "managers": [live],
        "cut": False,
        "can_manage": False,
    }
    serve(hub, "POST", path, 201, {"manager": live})
    assert tool.run("merge", "manager-set", "--org", org, "--person", live["person_id"])[1]["manager"] == live
    assert bodies(hub, "POST", "/merge-managers") == [{"person_id": live["person_id"]}]
    serve(hub, "POST", f"{path}/{live['id']}/end", 200, {"manager": ended})
    assert tool.run("merge", "manager-end", live["id"], "--org", org)[1]["manager"] == ended
    assert bodies(hub, "POST", "/end") == [{}]
    # an admin's decision: the hub refuses everyone else as it is
    serve(hub, "POST", path, 403, {"error": "forbidden"})
    found = tool.run("merge", "manager-set", "--org", org, "--person", uuid7())[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "forbidden")
    before = len(bodies(hub, "POST", "/merge-managers"))
    for argv, reason in (
        (("manager-set", "--org", org, "--person", "x"), "person"),
        (("manager-set", "--org", "x", "--person", uuid7()), "org"),
        (("manager-end", "x", "--org", org), "manager"),
        (("manager-end", uuid7(), "--org", "x"), "org"),
        (("managers", "--org", "x"), "org"),
    ):
        found = tool.run("merge", *argv)[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", reason), argv
    assert len(bodies(hub, "POST", "/merge-managers")) == before
    bad: Any
    for bad in (
        {"managers": [manager(person_id=None)], "cut": False},
        {"managers": [manager(set_at="now")], "cut": False},
        {"managers": [manager(ended_at="later")], "cut": False},
        {"managers": [manager(ended_by=uuid7())], "cut": False},  # an end names its time
        {"managers": [manager()], "cut": False, "can_manage": "no"},
        {"managers": ["x"], "cut": False},
        {"managers": []},
    ):
        serve(hub, "GET", path, 200, bad)
        assert tool.run("merge", "managers", "--org", org)[1]["reason"] == "response_invalid", bad
    assert all(p.startswith("/v1/") for p in asked_paths(hub))


# --- the hub, not the tool, decides who asks for a merge (ADR-1750) ---


def test_the_hosted_orchestrator_has_the_merge_controls_of_its_user() -> None:
    """ADR-1750: the agent tool in a session refuses no merge command; the hub admits the hosted orchestrator for its
    user like the user's local agents and refuses an orchestrator made from a session as a session
    (`agent_hub.merging.routes`, `tests/platform/hub/merging`), so neither side has a merge path the other lacks."""
    wg, org = uuid7(), uuid7()
    for argv in (
        ["merge", "request", PULL, "--wg", wg, "--base", "develop", "--head", HEAD],
        ["merge", "grant-set", "--wg", wg, "--person", uuid7(), "--repo", "DFXswiss/agent", "--base", "develop"],
        ["merge", "grant-revoke", uuid7(), "--wg", wg],
        ["merge", "freeze", "--org", org, "--on"],
        ["merge", "freeze", "--org", org, "--off"],
        ["merge", "manager-set", "--org", org, "--person", uuid7()],
        ["merge", "manager-end", uuid7(), "--org", org],
        ["merge", "target", PULL, "--wg", wg],
        ["merge", "list", "--wg", wg],
        ["merge", "show", uuid7(), "--wg", wg, "--follow"],
        ["merge", "cancel", uuid7(), "--wg", wg],
        ["merge", "grants", "--wg", wg],
        ["merge", "freeze", "--org", org],
        ["merge", "managers", "--org", org],
    ):
        assert relay.refused_in_session(argv) is False, argv
