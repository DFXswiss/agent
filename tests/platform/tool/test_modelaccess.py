"""`quotas --org`, `task model-consent --task` and `settings set --fallback/--fallback-platform` (ADR-081) against the
hub double, with the web client's checks of the answers (`web/src/core/credentials/orgQuotas.ts`)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import modelaccess
from agent_runner.crypto.ids import uuid7
from agent_runner.subscription_kinds import BY_KIND
from tests.platform.kind_cases import each_kind

from .conftest import Tool
from .fakes.model_access import model_access
from .hubfake import HubFake, User
from .seeding import default_wg, new_task, private_org, reader

AT = "2026-11-24T13:05:00.000Z"
LATER = "2026-11-24T14:05:00.000Z"
WINDOW = {"window": "five_hour", "used_percent": 100, "resets_at": LATER, "severity": "critical", "fetched_at": AT}
ANSWER: dict[str, Any] = {
    "own": {
        "windows": [WINDOW, {**WINDOW, "window": "monthly"}, "x"],
        "unreadable": None,
        "limited": {"at": AT, "until": LATER, "readable": True},
    },
    "operator": {"granted": True},
    "platform": {"available": True},
    # a hub of an older release still sends a count; the tool shows none (ADR-091 section 3b)
    "summary": {"usable": 1, "exhausted": 1, "next_release": LATER},
}


def test_org_quotas(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(hub, account)
    # nothing readable, no shared subscriptions released, no DFX access
    code, empty = tool.run("quotas", "--org", org)
    assert code == 0, empty
    assert empty == {
        "ok": True,
        "org_id": org,
        "own": {"quotas": [], "unreadable_since": None, "limited": None, "providers": []},
        "operator": {"granted": False},
        "platform": {"available": False},
    }
    model_access(hub).quotas[org] = ANSWER
    code, shown = tool.run("quotas", "--org", org)
    assert code == 0, shown
    assert [(bar["window"], bar["used_percent"], bar["resets_at"]) for bar in shown["own"]["quotas"]] == [
        ("five_hour", 100, LATER)
    ]
    assert shown["own"]["limited"] == {"at": AT, "until": LATER, "readable": True}
    assert shown["operator"] == {"granted": True}
    assert shown["platform"] == {"available": True}
    assert "summary" not in shown
    # not readable (a long-lived token): said honestly, with the last observed limit; a limit without readable time
    # or with a malformed end is no limit
    unreadable = copy.deepcopy(ANSWER)
    unreadable["own"] = {
        "windows": None,
        "unreadable": {"since": AT},
        "limited": {"at": AT, "until": None, "readable": False},
    }
    model_access(hub).quotas[org] = unreadable
    shown = tool.run("quotas", "--org", org)[1]
    assert shown["own"] == {
        "quotas": [],
        "unreadable_since": AT,
        "limited": {"at": AT, "until": None, "readable": False},
        "providers": [],
    }
    for limited in (
        "x",
        {"at": AT, "until": None},
        {"at": None, "until": None, "readable": True},
        {"at": "now", "until": None, "readable": True},
        {"at": AT, "until": "soon", "readable": True},
    ):
        unreadable["own"] = {"windows": [], "unreadable": {"since": "yesterday"}, "limited": limited}
        shown = tool.run("quotas", "--org", org)[1]
        assert (shown["own"]["limited"], shown["own"]["unreadable_since"]) == (None, None), limited
    # members only; unknown and malformed IDs
    assert tool.run("quotas", "--org", uuid7())[1]["hub_error"] == "not_found"
    assert tool.run("quotas", "--org", "x")[1]["error"] == "invalid_argument"
    other, _bob, team, _wg = reader(tool, hub, tmp_path)
    assert other.run("quotas", "--org", org)[1]["hub_error"] == "not_found"
    assert other.run("quotas", "--org", team)[1]["operator"] == {"granted": False}
    # without --org the user's own quotas as before
    assert tool.run("quotas")[1] == {
        "ok": True,
        "available": False,
        "quotas": [],
        "unreadable_since": None,
        "providers": [],
    }


@pytest.mark.parametrize("granted", [True, False])
def test_the_token_files_of_an_older_hub_are_not_shown(
    tool: Tool, hub: HubFake, account: User, *, granted: bool
) -> None:
    """A hub before 2026-12-27 lists the token files of the platform devices beside `granted`: the tool shows the
    release alone, whatever the list holds."""
    org = private_org(hub, account)
    file = {"label": "team-a", "state": "usable", "readable": True, "used_percent": 40, "resets_at": LATER}
    for listed in ([file], [], None, "x"):
        model_access(hub).quotas[org] = {**ANSWER, "operator": {"granted": granted, "subscriptions": listed}}
        code, shown = tool.run("quotas", "--org", org)
        assert code == 0, shown
        assert shown["operator"] == {"granted": granted}, listed
        assert "team-a" not in json.dumps(shown)


def test_org_quotas_answers_the_web_calls_malformed(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    path = ("GET", f"/v1/orgs/{org}/quotas")
    good = copy.deepcopy(ANSWER)
    broken_answers: list[dict[str, Any]] = [
        {**good, "own": None},
        {**good, "operator": "x"},
        {**good, "platform": None},
        {**good, "operator": {"granted": 1}},
        {**good, "platform": {"available": None}},
    ]
    for broken in broken_answers:

        def served(body: Any, request: Any, broken: dict[str, Any] = broken) -> tuple[int, Any]:
            return 200, broken

        hub.hooks[path] = served
        assert tool.run("quotas", "--org", org)[1]["reason"] == "response_invalid", broken


def test_model_consent(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    task = new_task(tool, default_wg(hub, account))
    code, shown = tool.run("task", "model-consent", "--task", task)
    assert code == 0, shown
    url = f"{hub.origin}/o/{private_org(hub, account)}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    assert shown == {"ok": True, "task_id": task, "url": url, "model_consent": True}
    assert model_access(hub).consents == [task]
    # writers only; unknown and malformed IDs
    assert tool.run("task", "model-consent", "--task", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "model-consent", "--task", uuid7())[1]["hub_error"] == "not_found"
    other, _bob, _org, _wg = reader(tool, hub, tmp_path)
    assert other.run("task", "model-consent", "--task", task)[1]["hub_error"] == "not_found"
    assert model_access(hub).consents == [task]
    hub.hooks[("POST", f"/v1/tasks/{task}/model-consent")] = lambda body, request: (200, {"task_id": task})
    assert tool.run("task", "model-consent", "--task", task)[1]["reason"] == "response_invalid"


def test_settings_fallback(tool: Tool, hub: HubFake, account: User) -> None:
    # a hub of an older release (no `fallback` in the settings) gets the body it knows
    document = tool.run("settings", "set", "--locale", "de")[1]
    assert document["settings"] == {"model_access": "auto", "model_id": None, "locale": "de"}
    # an option asks for it: the other one keeps its default
    document = tool.run("settings", "set", "--fallback", "on")[1]
    assert document["settings"]["fallback"] == {"own_to_dfx": True, "operator_to_platform": True}
    document = tool.run("settings", "set", "--fallback-platform", "off")[1]
    assert document["settings"]["fallback"] == {"own_to_dfx": True, "operator_to_platform": False}
    # the stored settings are sent back unchanged with another change
    document = tool.run("settings", "set", "--model-access", "subscription")[1]
    assert document["settings"] == {
        "model_access": "subscription",
        "model_id": None,
        "locale": "de",
        "fallback": {"own_to_dfx": True, "operator_to_platform": False},
    }
    sent = [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("PUT", "/v1/me/settings")]
    assert sent[-1]["fallback"] == {"own_to_dfx": True, "operator_to_platform": False}
    assert "fallback" not in sent[0]
    document = tool.run("settings", "set", "--fallback", "off", "--fallback-platform", "on")[1]
    assert document["settings"]["fallback"] == {"own_to_dfx": False, "operator_to_platform": True}
    assert tool.run("settings", "set", "--fallback", "maybe")[1]["error"] == "invalid_argument"


def _settings_sent(hub: HubFake) -> list[dict[str, Any]]:
    return [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("PUT", "/v1/me/settings")]


def test_settings_subagent_model(tool: Tool, hub: HubFake, account: User) -> None:
    """`settings set --subagent-model <model-id|default>` (ADR-1032): the model of the person's subagents."""
    sonnet = "claude-sonnet-5-5"
    # without the option the body names no such field: the hub keeps the stored one
    assert tool.run("settings", "set", "--locale", "de")[0] == 0
    assert _settings_sent(hub)[-1] == {"model_access": "auto", "model_id": None, "locale": "de"}
    # a model sets it; the main agent's model is another option and stays
    code, document = tool.run("settings", "set", "--subagent-model", sonnet)
    assert code == 0, document
    assert _settings_sent(hub)[-1] == {
        "model_access": "auto",
        "model_id": None,
        "locale": "de",
        "subagent_model_id": sonnet,
    }
    assert document["settings"]["subagent_model_id"] == sonnet
    # `status` shows it in the settings, next to the model
    shown = tool.run("status")[1]["settings"]
    assert (shown["model_id"], shown["subagent_model_id"]) == (None, sonnet)
    assert tool.run("settings", "set", "--model", "claude-opus-5-5", "--subagent-model", sonnet)[0] == 0
    assert (_settings_sent(hub)[-1]["model_id"], _settings_sent(hub)[-1]["subagent_model_id"]) == (
        "claude-opus-5-5",
        sonnet,
    )
    # `default` clears it: like the main agent
    assert tool.run("settings", "set", "--subagent-model", "default")[0] == 0
    assert _settings_sent(hub)[-1]["subagent_model_id"] is None
    # only the form is checked here; nothing is sent for a malformed one
    before = len(_settings_sent(hub))
    refused = tool.run("settings", "set", "--subagent-model", "a model")[1]
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "model_invalid")
    assert len(_settings_sent(hub)) == before
    # a model the hub does not offer for the access preference: its refusal names `agent-platform models`
    pointer = ["/subagent_model_id"]
    hub.hooks[("PUT", "/v1/me/settings")] = lambda body, request: (
        400,
        {"error": "params_invalid", "detail": {"pointers": pointer}},
    )
    unknown = tool.run("settings", "set", "--subagent-model", "claude-unknown")[1]
    assert (unknown["error"], unknown["reason"], unknown["hub_error"]) == (
        "invalid_argument",
        "model_unknown",
        "params_invalid",
    )
    # any other refusal of the hub passes as it is
    pointer[0] = "/model_id"
    other = tool.run("settings", "set", "--model", "claude-unknown")[1]
    assert (other["hub_error"], other.get("reason")) == ("params_invalid", None)
    assert other["error"] != "invalid_argument"


def test_subagent_body() -> None:
    assert modelaccess.subagent_body(None) == {}
    assert modelaccess.subagent_body("default") == {"subagent_model_id": None}
    assert modelaccess.subagent_body("claude-sonnet-5-5") == {"subagent_model_id": "claude-sonnet-5-5"}


def test_fallback_body() -> None:
    assert modelaccess.fallback_body(None, None, None) is None
    assert modelaccess.fallback_body({"fallback": None}, None, None) is None
    assert modelaccess.fallback_body({"fallback": {"own_to_dfx": "yes"}}, None, None) == {
        "own_to_dfx": False,
        "operator_to_platform": True,
    }
    assert modelaccess.fallback_body("broken", "on", "off") == {"own_to_dfx": True, "operator_to_platform": False}


@each_kind()
def test_the_quotas_of_every_provider_are_shown_with_the_same_fields(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """`providers` of both reads: the newest reading per window, since when it is refused and the limit, at the
    provider's name; an entry without its form is left out."""
    org, family = private_org(hub, account), BY_KIND[subscription_kind].family
    row = {"provider": family, **ANSWER["own"], "unreadable": {"since": AT}}
    providers = [row, "x", {**row, "provider": "Not a family!"}, {**row, "provider": None}]
    model_access(hub).quotas[org] = {**ANSWER, "own": {**ANSWER["own"], "providers": providers}}
    hub.hooks[("GET", "/v1/me/quotas")] = lambda body, request: (
        200,
        {"quotas": [], "unreadable": None, "providers": providers},
    )
    of_org, mine = tool.run("quotas", "--org", org)[1]["own"], tool.run("quotas")[1]
    [shown] = of_org["providers"]
    assert mine["providers"] == [shown]
    assert shown == {
        "provider": family,
        "quotas": of_org["quotas"],
        "unreadable_since": AT,
        "limited": {"at": AT, "until": LATER, "readable": True},
    }
