"""Merge requests and merge policies in the agent tool (contracts/changes/HUB-MERGE-REQUESTS.md,
`agent_platform.mergerequests`) against hub doubles: the switch, the exact target a person confirms, a release route
confirmed only on purpose, denial and authorization refusals, stale heads, replays, the hub's progress followed until
final, withdraw, the decision history, the separately privileged policies, malformed answers, an outage of the hub, and
that a session never asks for a merge. Nothing here talks to GitHub: every path is the hub's."""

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


def target(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "repo": "DFXswiss/agent",
        "number": 42,
        "base": "develop",
        "head_sha": HEAD,
        "route": "feature",
        "pr_state": "open",
        "draft": False,
        "read_at": TIME,
        "may_request": True,
        "refusal": None,
        "open_request": None,
    }
    return {**found, **changes}


def request(wg: str, **changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "wg_id": wg,
        "repo": "DFXswiss/agent",
        "number": 42,
        "base": "develop",
        "head_sha": HEAD,
        "route": "feature",
        "requested_by": uuid7(),
        "requested_at": TIME,
        "updated_at": TIME,
        "decided_by": "person",
        "policy": None,
        "state": "received",
        "reasons": [],
        "progress": [{"step": "authorized", "state": "done", "at": TIME}],
        "merged_sha": None,
        "can_withdraw": True,
    }
    return {**found, **changes}


def event(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "at": TIME,
        "event": "requested",
        "actor_kind": "person",
        "actor_id": uuid7(),
        "policy": None,
        "head_sha": HEAD,
        "reason": None,
    }
    return {**found, **changes}


def policy(wg: str, **changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "version": 1,
        "wg_id": wg,
        "repo": "DFXswiss/agent",
        "base": "develop",
        "kind": "grant",
        "persons": [uuid7()],
        "release": False,
        "until": None,
        "set_by": uuid7(),
        "set_at": TIME,
        "ended_by": None,
        "ended_at": None,
    }
    return {**found, **changes}


def bodies(hub: HubFake, method: str, suffix: str) -> list[Any]:
    found = [r for r in hub.requests if r.method == method and r.path.endswith(suffix)]
    return [json.loads(r.raw) if r.raw else None for r in found]


def github_calls(hub: HubFake) -> list[str]:
    """Every path the tool asked that is not one of the hub's `/v1/` routes (none may exist: the tool asks the hub)."""
    return [r.path for r in hub.requests if not r.path.startswith("/v1/")]


@pytest.fixture
def wg(hub: HubFake, account: User) -> str:
    hub.features = {"merge_requests": True}
    return default_wg(hub, account)


def serve(hub: HubFake, method: str, path: str, status: int, answer: Any) -> None:
    hub.hooks[(method, path)] = lambda body, request: (status, answer)


# --- the switch ---


def test_every_command_ends_while_the_switch_is_off(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    org = private_org(hub, account)
    for features in (None, {}, {"merge_requests": False}, {"merge_requests": "true"}):
        hub.features = features
        for argv in (
            ("merge", "target", "DFXswiss/agent#42", "--wg", wg),
            ("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD),
            ("merge", "list", "--wg", wg),
            ("merge", "show", uuid7(), "--wg", wg),
            ("merge", "withdraw", uuid7(), "--wg", wg),
            ("merge", "policies", "--org", org),
            ("merge", "policy-end", uuid7(), "--org", org),
        ):
            before = len(hub.requests)
            found = tool.run(*argv)[1]
            assert (found["error"], found["reason"]) == ("hub_refused", "merge_requests_off"), (features, argv)
            asked = [r.path for r in hub.requests[before:]]
            assert all(path == "/v1/config" for path in asked), asked


# --- the exact target and the request ---


def test_request_confirms_the_exact_target_then_asks_the_hub(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    stored = request(wg)
    serve(hub, "GET", f"{base}/merge-target", 200, target())
    serve(hub, "POST", f"{base}/merge-requests", 201, {"merge_request": stored})
    shown = tool.run("merge", "target", "https://github.com/DFXswiss/agent/pull/42", "--wg", wg)[1]
    assert shown == {"ok": True, "wg_id": wg, "target": target()}
    found = tool.run("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD)[1]
    assert found == {"ok": True, "wg_id": wg, "merge_request": stored}
    assert bodies(hub, "POST", "/merge-requests") == [
        {"repo": "DFXswiss/agent", "number": 42, "base": "develop", "head_sha": HEAD}
    ]
    asked = [r.query for r in hub.requests if r.path.endswith("/merge-target")]
    assert asked == [{"repo": "DFXswiss/agent", "number": "42"}] * 2, asked
    assert github_calls(hub) == []


@pytest.mark.parametrize(
    ("typed_base", "typed_head"),
    [("develop", NEW_HEAD), ("staging", HEAD), ("Develop", HEAD)],
)
def test_a_stale_or_other_target_is_never_asked(
    tool: Tool, hub: HubFake, wg: str, typed_base: str, typed_head: str
) -> None:
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-target", 200, target())
    found = tool.run("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", typed_base, "--head", typed_head)[1]
    assert (found["error"], found["reason"], found["base"], found["head_sha"]) == (
        "hub_refused",
        "target_moved",
        "develop",
        HEAD,
    )
    assert bodies(hub, "POST", "/merge-requests") == []


def test_head_and_base_must_be_whole(tool: Tool, hub: HubFake, wg: str) -> None:
    for base, head, reason in (
        ("develop", HEAD[:12], "head"),
        ("develop", HEAD.upper(), "head"),
        ("dev elop", HEAD, "base"),
    ):
        found = tool.run("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", base, "--head", head)[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", reason)
    assert [r.path for r in hub.requests if "merge" in r.path] == []


def test_a_release_route_is_asked_only_when_confirmed(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    release = target(base="staging", route="release", number=7)
    serve(hub, "GET", f"{base}/merge-target", 200, release)
    argv: tuple[str, ...] = ("merge", "request", "DFXswiss/agent#7", "--wg", wg, "--base", "staging", "--head", HEAD)
    found = tool.run(*argv)[1]
    assert (found["error"], found["reason"], found["route"]) == ("invalid_argument", "release_unconfirmed", "release")
    stored = request(wg, base="staging", route="release", number=7)
    serve(hub, "POST", f"{base}/merge-requests", 201, {"merge_request": stored})
    assert tool.run(*argv, "--release")[1]["merge_request"] == stored
    # --release on a feature route is a mistake, never a silent request
    serve(hub, "GET", f"{base}/merge-target", 200, target())
    argv = ("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD, "--release")
    found = tool.run(*argv)[1]
    assert (found["error"], found["reason"]) == ("invalid_argument", "release_mismatch")
    assert len(bodies(hub, "POST", "/merge-requests")) == 1


@pytest.mark.parametrize("refusal", ["no_grant", "release_not_granted", "frozen", "not_core", "grant_ended"])
def test_the_hubs_refusal_of_the_target_ends_before_a_write(tool: Tool, hub: HubFake, wg: str, refusal: str) -> None:
    serve(hub, "GET", f"/v1/workgroups/{wg}/merge-target", 200, target(may_request=False, refusal=refusal))
    found = tool.run("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", refusal)
    assert bodies(hub, "POST", "/merge-requests") == []


def test_refusals_of_the_write_in_the_tools_words(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    serve(hub, "GET", f"{base}/merge-target", 200, target())
    argv = ("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD)
    # the head moved between the read and the write: the hub names the current target
    serve(hub, "POST", f"{base}/merge-requests", 409, {"error": "target_moved", "detail": target(head_sha=NEW_HEAD)})
    found = tool.run(*argv)[1]
    assert (found["reason"], found["head_sha"], found["base"]) == ("target_moved", NEW_HEAD, "develop")
    # a replay or a second request of the same pull request: the open one is named
    open_id = uuid7()
    serve(hub, "POST", f"{base}/merge-requests", 409, {"error": "duplicate", "detail": {"id": open_id}})
    found = tool.run(*argv)[1]
    assert (found["reason"], found["request_id"]) == ("duplicate", open_id)
    serve(hub, "POST", f"{base}/merge-requests", 409, {"error": "duplicate", "detail": {"id": "x"}})
    assert "request_id" not in tool.run(*argv)[1]
    # the grant was revoked between the read and the write
    serve(hub, "POST", f"{base}/merge-requests", 403, {"error": "grant_missing"})
    found = tool.run(*argv)[1]
    assert (found["error"], found["hub_error"], found["reason"]) == ("hub_refused", "grant_missing", "no_grant")
    for code, status in (("forbidden", 403), ("not_found", 404), ("request_invalid", 400)):
        serve(hub, "POST", f"{base}/merge-requests", status, {"error": code})
        found = tool.run(*argv)[1]
        assert (found["error"], found["hub_error"]) == ("hub_refused", code)
        assert "reason" not in found


def test_an_outage_of_the_hub_is_named_and_nothing_is_assumed(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    serve(hub, "GET", f"{base}/merge-target", 503, {"error": "unavailable"})
    found = tool.run("merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD)[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "unavailable")
    assert bodies(hub, "POST", "/merge-requests") == []


# --- list, show, follow, withdraw ---


def test_list_and_show_with_the_decision_history(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    auto = request(wg, requested_by=None, decided_by="policy", policy={"id": uuid7(), "version": 3}, state="queued")
    mine = request(wg, state="denied", reasons=[{"code": "review2"}], can_withdraw=False)
    serve(hub, "GET", f"{base}/merge-requests", 200, {"items": [auto, mine], "next_cursor": "c1"})
    found = tool.run("merge", "list", "--wg", wg, "--pull", "DFXswiss/agent#42", "--page-size", "10")[1]
    assert found == {"ok": True, "wg_id": wg, "items": [auto, mine], "next_cursor": "c1"}
    asked = next(r.query for r in hub.requests if r.path == f"{base}/merge-requests")
    assert asked == {"state": "open", "limit": "10", "repo": "DFXswiss/agent", "number": "42"}
    history = [
        event(),
        event(event="queued", actor_kind="hub", actor_id=None),
        event(event="denied", actor_kind="hub", actor_id=None, reason="review2"),
    ]
    serve(hub, "GET", f"{base}/merge-requests/{mine['id']}", 200, {
        "merge_request": mine, "history": history, "history_cut": False,
    })  # fmt: skip
    shown = tool.run("merge", "show", mine["id"], "--wg", wg)[1]
    assert shown == {"ok": True, "wg_id": wg, "merge_request": mine, "history": history, "history_cut": False}
    for argv in (("--state", "all"), ("--page-size", "0"), ("--page-size", "51")):
        assert tool.run("merge", "list", "--wg", wg, *argv)[1]["error"] == "invalid_argument", argv


def test_follow_reads_the_hub_until_final(tool: Tool, hub: HubFake, wg: str, monkeypatch: pytest.MonkeyPatch) -> None:
    base = f"/v1/workgroups/{wg}"
    first = request(wg, state="queued")
    states = [
        first,
        {**first, "state": "checking"},
        {**first, "state": "merging", "can_withdraw": False},
        {**first, "state": "merged", "merged_sha": MERGED, "can_withdraw": False},
    ]
    answers = iter(states)
    hub.hooks[("GET", f"{base}/merge-requests/{first['id']}")] = lambda body, request: (
        200,
        {"merge_request": next(answers), "history": [], "history_cut": False},
    )
    waits: list[float] = []
    monkeypatch.setattr(mergerequests, "SLEEP", waits.append)
    found = tool.run("merge", "show", first["id"], "--wg", wg, "--follow")[1]
    assert found["followed"] == ["queued", "checking", "merging", "merged"]
    assert (found["final"], found["merge_request"]["merged_sha"]) == (True, MERGED)
    assert waits == [mergerequests.FOLLOW_SECONDS] * 3
    assert github_calls(hub) == []


def test_follow_ends_at_its_timeout_without_a_final_state(
    tool: Tool, hub: HubFake, wg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = f"/v1/workgroups/{wg}"
    stuck = request(wg, state="checking", reasons=[{"code": "github_unavailable"}])
    serve(hub, "GET", f"{base}/merge-requests/{stuck['id']}", 200, {
        "merge_request": stuck, "history": [], "history_cut": False,
    })  # fmt: skip
    now = [0.0]
    monkeypatch.setattr(mergerequests, "CLOCK", lambda: now[0])
    monkeypatch.setattr(mergerequests, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds))
    found = tool.run("merge", "show", stuck["id"], "--wg", wg, "--follow", "--timeout", "12")[1]
    assert (found["final"], found["followed"]) == (False, ["checking"])
    assert found["merge_request"]["reasons"] == [{"code": "github_unavailable"}]
    for argv in (("--timeout", "5"), ("--follow", "--timeout", "0"), ("--follow", "--timeout", "3601")):
        assert tool.run("merge", "show", stuck["id"], "--wg", wg, *argv)[1]["error"] == "invalid_argument"


def test_withdraw(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    withdrawn = request(wg, state="withdrawn", can_withdraw=False, reasons=[{"code": "withdrawn"}])
    path = f"{base}/merge-requests/{withdrawn['id']}/withdraw"
    serve(hub, "POST", path, 200, {"merge_request": withdrawn})
    assert tool.run("merge", "withdraw", withdrawn["id"], "--wg", wg)[1]["merge_request"] == withdrawn
    assert bodies(hub, "POST", "/withdraw") == [{}]
    serve(hub, "POST", path, 409, {"error": "final"})
    assert tool.run("merge", "withdraw", withdrawn["id"], "--wg", wg)[1]["hub_error"] == "final"
    serve(hub, "POST", path, 403, {"error": "forbidden"})
    assert tool.run("merge", "withdraw", withdrawn["id"], "--wg", wg)[1]["hub_error"] == "forbidden"
    assert tool.run("merge", "withdraw", "x", "--wg", wg)[1]["error"] == "invalid_argument"


def test_show_refuses_a_request_of_another_workgroup_or_id(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    mine = request(wg)
    for served in (request(uuid7(), id=mine["id"]), request(wg)):
        serve(hub, "GET", f"{base}/merge-requests/{mine['id']}", 200, {
            "merge_request": served, "history": [], "history_cut": False,
        })  # fmt: skip
        assert tool.run("merge", "show", mine["id"], "--wg", wg)[1]["reason"] == "response_invalid"


# --- answers out of the contract's form ---


def test_malformed_answers_are_refused(tool: Tool, hub: HubFake, wg: str) -> None:
    base = f"/v1/workgroups/{wg}"
    bad: Any
    answer: Any
    for bad in (
        [],
        {**target(), "extra": 1},
        target(head_sha="a" * 39),
        target(route="hotfix"),
        target(may_request=False),  # a refusal must be named
        target(refusal="no_grant"),  # and only then
        target(refusal="No Grant", may_request=False),
        target(number=0),
    ):
        serve(hub, "GET", f"{base}/merge-target", 200, bad)
        assert tool.run("merge", "target", "DFXswiss/agent#42", "--wg", wg)[1]["reason"] == "response_invalid", bad
    for bad in (
        request(wg, state="done"),
        request(wg, state="merged"),  # merged names its commit
        request(wg, merged_sha=MERGED),  # and only merged does
        request(wg, state="denied"),  # a final request cannot be withdrawn
        request(wg, decided_by="policy"),  # a policy's decision names its policy
        request(wg, policy={"id": uuid7(), "version": 1}),  # a person's request names none
        request(wg, reasons=[{"code": "x", "text": "free"}]),
        request(wg, progress=[{"step": "fly", "state": "done", "at": TIME}]),
        {k: v for k, v in request(wg).items() if k != "can_withdraw"},
    ):
        serve(hub, "GET", f"{base}/merge-requests", 200, {"items": [bad], "next_cursor": None})
        assert tool.run("merge", "list", "--wg", wg)[1]["reason"] == "response_invalid", bad
    for answer in ({"items": []}, {"items": "x", "next_cursor": None}, {"items": [], "next_cursor": 1}):
        serve(hub, "GET", f"{base}/merge-requests", 200, answer)
        assert tool.run("merge", "list", "--wg", wg)[1]["reason"] == "response_invalid", answer
    mine = request(wg)
    for history, cut in (
        ([event(actor_kind="hub")], False),  # only a person names a person
        ([event(event="merged_by_github")], False),
        ([event()], "no"),
        ([event()] * 201, True),
    ):
        serve(hub, "GET", f"{base}/merge-requests/{mine['id']}", 200, {
            "merge_request": mine, "history": history, "history_cut": cut,
        })  # fmt: skip
        assert tool.run("merge", "show", mine["id"], "--wg", wg)[1]["reason"] == "response_invalid"


# --- policies: a separate right ---


def test_policies_are_listed_set_and_ended(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    org = private_org(hub, account)
    path = f"/v1/orgs/{org}/merge-policies"
    grant = policy(wg)
    ended = {**grant, "version": 2, "ended_by": account.id, "ended_at": TIME}
    serve(hub, "GET", path, 200, {"policies": [grant], "cut": False, "can_manage": False})
    found = tool.run("merge", "policies", "--org", org, "--wg", wg)[1]
    assert found == {"ok": True, "org_id": org, "policies": [grant], "cut": False, "can_manage": False}
    assert any(r.path == path and r.query == {"wg": wg} for r in hub.requests)
    serve(hub, "POST", path, 201, {"policy": grant})
    person = grant["persons"][0]
    argv = ("merge", "policy-set", "--wg", wg, "--repo", "DFXswiss/agent", "--base", "develop")
    assert tool.run(*argv, "--kind", "grant", "--person", person, "--person", person)[1]["policy"] == grant
    tool.run(*argv, "--kind", "grant", "--person", person, "--release", "--until", TIME)
    assert bodies(hub, "POST", "/merge-policies") == [
        {"wg_id": wg, "repo": "DFXswiss/agent", "base": "develop", "kind": "grant", "persons": [person],
         "release": False},
        {"wg_id": wg, "repo": "DFXswiss/agent", "base": "develop", "kind": "grant", "persons": [person],
         "release": True, "until": TIME},
    ]  # fmt: skip
    serve(hub, "POST", f"{path}/{grant['id']}/end", 200, {"policy": ended})
    assert tool.run("merge", "policy-end", grant["id"], "--org", org)[1]["policy"] == ended


def test_policy_refusals(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    org = private_org(hub, account)
    path = f"/v1/orgs/{org}/merge-policies"
    argv = ("merge", "policy-set", "--wg", wg, "--repo", "DFXswiss/agent", "--base", "develop")
    person = uuid7()
    for extra, reason in (
        (("--kind", "grant"), "persons"),
        (("--kind", "grant", "--person", "x"), "persons"),
        (("--kind", "unattended", "--person", person, "--release"), "release_unattended"),
        (("--kind", "grant", "--person", person, "--until", "tomorrow"), "until"),
    ):
        found = tool.run(*argv, *extra)[1]
        assert (found["error"], found.get("reason")) == ("invalid_argument", reason), extra
    assert bodies(hub, "POST", "/merge-policies") == []
    # without the separate right the hub refuses, whatever else the person may do
    serve(hub, "POST", path, 403, {"error": "forbidden"})
    found = tool.run(*argv, "--kind", "grant", "--person", person)[1]
    assert (found["error"], found["hub_error"]) == ("hub_refused", "forbidden")
    serve(hub, "POST", f"{path}/{person}/end", 403, {"error": "forbidden"})
    assert tool.run("merge", "policy-end", person, "--org", org)[1]["hub_error"] == "forbidden"
    for bad in (
        {"policies": [policy(wg, kind="unattended", release=True)], "cut": False, "can_manage": True},
        {"policies": [policy(wg, persons=[])], "cut": False, "can_manage": True},
        {"policies": [policy(wg, ended_by=uuid7())], "cut": False, "can_manage": True},
        {"policies": [policy(wg, version=0)], "cut": False, "can_manage": True},
        {"policies": [], "cut": False},
        {"policies": [], "cut": False, "can_manage": "yes"},
    ):
        serve(hub, "GET", path, 200, bad)
        assert tool.run("merge", "policies", "--org", org)[1]["reason"] == "response_invalid", bad


# --- a session never asks for a merge ---


def test_a_session_never_asks_for_or_grants_a_merge() -> None:
    wg, org = uuid7(), uuid7()
    for argv in (
        ["merge", "request", "DFXswiss/agent#42", "--wg", wg, "--base", "develop", "--head", HEAD],
        ["merge", "policy-set", "--wg", wg, "--repo", "DFXswiss/agent", "--base", "develop", "--kind", "grant"],
        ["merge", "policy-end", uuid7(), "--org", org],
    ):
        assert relay.refused_in_session(argv) is True, argv
    for argv in (
        ["merge", "target", "DFXswiss/agent#42", "--wg", wg],
        ["merge", "list", "--wg", wg],
        ["merge", "show", uuid7(), "--wg", wg, "--follow"],
        ["merge", "withdraw", uuid7(), "--wg", wg],
        ["merge", "policies", "--org", org],
    ):
        assert relay.refused_in_session(argv) is False, argv
