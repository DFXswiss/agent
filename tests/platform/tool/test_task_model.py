"""The task's model in the agent tool (ADR-641 section 7) against the hub double: `task create --model`, `task start
--model`, `task model --task --model <model|default>`, the model in the rows of `task show` and `task list`, and
`models [--org]`, the hub's one list of the models one can choose (`window new --model`: `test_window.py`)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import hub as hub_module
from agent_platform import modelaccess
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from tests.platform.kind_cases import each_kind

from .conftest import Tool
from .fakes.model_access import model_access
from .hubfake import HubFake, User
from .seeding import default_wg, new_task, private_org, reader

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
LATER = "2026-12-04T18:00:00.000Z"
PRICES = {"input": 5, "output": 25, "cache_read": 0.5, "cache_write": 6.25}
ACCESS: list[Any] = [
    {"kind": "subscription", "available": True, "reason": None, "until": None},
    {"kind": "operator", "available": False, "reason": "quota_used_up", "until": LATER},
    {"kind": "api_key", "available": False, "reason": "no_access", "until": None},
    {"kind": "platform", "available": False, "reason": "not_offered", "until": None},
    # quota used up without a known end, and not offered without a reason
    {"kind": "operator", "available": False, "reason": "quota_used_up", "until": None},
    {"kind": "platform", "available": False, "reason": None, "until": None},
    # an access the person's access preference does not use
    {"kind": "api_key", "available": False, "reason": "not_preferred", "until": None},
    # a DFX access the person's fallback settings bar
    {"kind": "platform", "available": False, "reason": "dfx_setting", "until": None},
    # left out: not an object, an unknown kind, no flag, an unknown reason, a malformed end
    "x",
    {"kind": "other", "available": True, "reason": None, "until": None},
    {"kind": "platform", "available": "yes", "reason": None, "until": None},
    {"kind": "platform", "available": False, "reason": "why", "until": None},
    {"kind": "platform", "available": False, "reason": "quota_used_up", "until": "soon"},
]
MODEL: dict[str, Any] = {
    "model_id": OPUS,
    "label": "Opus 5.5",
    "retires": None,
    "context_window": 1000000,
    "max_output": 128000,
    "price_per_mtok": PRICES,
    "available": True,
    "state": "available",
    "until": None,
    "selectable": True,
    "access": ACCESS,
}
FABLE: dict[str, Any] = {
    **MODEL,
    "model_id": "claude-fable-5",
    "label": "Fable 5",
    "retires": "2027-06-01",
    "context_window": "big",
    "max_output": None,
    "price_per_mtok": "cheap",
    "available": False,
    "state": "quota_used_up",
    "until": LATER,
    "selectable": True,
    "access": None,
}
ANSWER: dict[str, Any] = {
    "default": {"model_access": "subscription", "model_id": SONNET},
    "models": [
        MODEL,
        FABLE,
        "x",
        {**MODEL, "model_id": "bad id"},
        {**MODEL, "label": 5},
        {**MODEL, "available": "yes"},
        {**MODEL, "state": "tired"},
        {**MODEL, "until": "soon"},
        {**MODEL, "selectable": "yes"},
        {**MODEL, "retires": "soon"},
        {**MODEL, "retires": 20270601},
    ],
    "withheld": [
        {"model_id": "claude-mythos-1", "label": "Mythos", "reason": "verified_organizations_only"},
        {"model_id": "claude-opus-4-1", "label": "Opus 4.1", "reason": "retired"},
        "x",
        {"model_id": "bad id", "label": "Bad", "reason": "retired"},
        {"model_id": "claude-x", "label": None, "reason": "retired"},
        {"model_id": "claude-x", "label": "X", "reason": "gone"},
    ],
}


def _bodies(hub: HubFake, method: str, path: str) -> list[dict[str, Any]]:
    return [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == (method, path)]


def _order(hub: HubFake, task: str) -> list[str]:
    wanted = {("PUT", f"/v1/tasks/{task}/model"): "model", ("POST", f"/v1/tasks/{task}/prompts"): "prompt"}
    return [wanted[(r.method, r.path)] for r in hub.requests if (r.method, r.path) in wanted]


# --- task create, task start, task model ---


def test_task_create_sends_the_chosen_model(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Fix it", "--model", OPUS)
    assert code == 0, created
    assert created["model_id"] == OPUS
    assert _bodies(hub, "POST", "/v1/tasks")[-1]["model_id"] == OPUS
    assert hub.tasks[created["task_id"]]["task"]["model_id"] == OPUS
    # without --model: none is sent, the person's default applies (null)
    plain = tool.run("task", "create", "--wg", wg, "--text", "Fix it")[1]
    assert plain["model_id"] is None
    assert "model_id" not in _bodies(hub, "POST", "/v1/tasks")[-1]
    # the form is checked here, before anything is sent; a model the hub does not offer is the hub's refusal
    sent = len(_bodies(hub, "POST", "/v1/tasks"))
    invalid = tool.run("task", "create", "--wg", wg, "--text", "Fix it", "--model", "/opus")[1]
    assert (invalid["error"], invalid["reason"]) == ("invalid_argument", "model_invalid")
    assert "agent-platform models" in invalid["next"]
    assert len(_bodies(hub, "POST", "/v1/tasks")) == sent
    unknown = tool.run("task", "create", "--wg", wg, "--text", "Fix it", "--model", "claude-opus-4")[1]
    assert (unknown["error"], unknown["reason"], unknown["hub_error"]) == (
        "invalid_argument",
        "model_unknown",
        "params_invalid",
    )
    assert "agent-platform models --org <org_id>" in unknown["next"]


def test_task_start_chooses_the_model_first(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = tool.run("task", "capture", "--wg", wg, "--title", "Look at topic xy")[1]["task_id"]
    # a blank prompt and a malformed model are refused before anything is changed
    blank = tool.run("task", "start", "--task", task, "--text", " ", "--model", OPUS)[1]
    assert blank["error"] == "invalid_argument"
    malformed = tool.run("task", "start", "--task", task, "--model", "a b")[1]
    assert malformed["reason"] == "model_invalid"
    assert _order(hub, task) == []
    # a model the hub does not offer: refused, the task is not started
    unknown = tool.run("task", "start", "--task", task, "--model", "claude-opus-1")[1]
    assert unknown["reason"] == "model_unknown"
    assert _order(hub, task) == ["model"]
    code, started = tool.run("task", "start", "--task", task, "--model", OPUS)
    assert code == 0, started
    assert (started["model_id"], started["status"]) == (OPUS, "inProgress")
    assert _order(hub, task) == ["model", "model", "prompt"]
    assert hub.tasks[task]["task"]["model_id"] == OPUS
    assert model_access(hub).task_models == [(task, OPUS)]
    # without --model the start changes no model
    other = tool.run("task", "capture", "--wg", wg, "--title", "Another one")[1]["task_id"]
    assert tool.run("task", "start", "--task", other)[1]["model_id"] is None
    assert _order(hub, other) == ["prompt"]


def test_task_model_changes_and_clears_it(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    task = new_task(tool, default_wg(hub, account))
    code, chosen = tool.run("task", "model", "--task", task, "--model", SONNET)
    assert code == 0, chosen
    url = f"{hub.origin}/o/{private_org(hub, account)}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    assert chosen == {"ok": True, "task_id": task, "url": url, "model_id": SONNET}
    assert _bodies(hub, "PUT", f"/v1/tasks/{task}/model")[-1] == {"model_id": SONNET}
    assert tool.run("task", "show", "--task", task)[1]["task"]["model_id"] == SONNET
    # default clears it: null, the person's default
    assert tool.run("task", "model", "--task", task, "--model", "default")[1]["model_id"] is None
    assert _bodies(hub, "PUT", f"/v1/tasks/{task}/model")[-1] == {"model_id": None}
    assert hub.tasks[task]["task"]["model_id"] is None
    # the form here, the model at the hub, the task's owner only (unknown: 404; known, of someone else: 403)
    assert tool.run("task", "model", "--task", task, "--model", "/x")[1]["reason"] == "model_invalid"
    assert tool.run("task", "model", "--task", task, "--model", "claude-opus-1")[1]["reason"] == "model_unknown"
    assert tool.run("task", "model", "--task", "x", "--model", SONNET)[1]["error"] == "invalid_argument"
    assert tool.run("task", "model", "--task", uuid7(), "--model", SONNET)[1]["hub_error"] == "not_found"
    other, _bob, _org, _wg = reader(tool, hub, tmp_path)
    assert other.run("task", "model", "--task", task, "--model", SONNET)[1]["hub_error"] == "forbidden"
    assert model_access(hub).task_models == [(task, SONNET), (task, None)]


def test_task_model_by_the_owner_only(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """The task runs on its owner's accesses: another writer of its workgroup gets `403 forbidden` with the reason
    `task_owner_only` and a next step that says who may (ADR-641 section 1, `agent_hub.models.choice`)."""
    other, bob, _team, wg = reader(tool, hub, tmp_path)
    granted = tool.run("wg", "grant", "--wg", wg, "--user", bob.id, "--access", "write")
    assert granted[0] == 0, granted
    task = new_task(tool, wg)
    refused = other.run("task", "model", "--task", task, "--model", SONNET)[1]
    assert (refused["error"], refused["hub_error"], refused["status"], refused["reason"]) == (
        "hub_refused",
        "forbidden",
        403,
        "task_owner_only",
    )
    assert refused["next"].startswith("Only the task's owner chooses its model")
    assert other.run("task", "model", "--task", task, "--model", "default")[1]["reason"] == "task_owner_only"
    # the writer's own task is theirs to change
    own = new_task(other, wg)
    assert other.run("task", "model", "--task", own, "--model", SONNET)[1]["model_id"] == SONNET
    assert model_access(hub).task_models == [(own, SONNET)]


def test_model_refusal_maps_only_the_model_pointer() -> None:
    def refused(code: str, pointers: object) -> PlatformError:
        error = PlatformError("hub_refused", hub_error=code, status=400)
        error.detail = {"pointers": pointers}
        return error

    assert modelaccess.model_refusal(refused("params_invalid", ["/model_id"])).fields["reason"] == "model_unknown"
    for other in (refused("params_invalid", ["/title"]), refused("params_invalid", "/model_id"), refused("x", [])):
        assert modelaccess.model_refusal(other) is other
    assert modelaccess.model_choice(None) is None
    assert modelaccess.model_of(5) is None
    assert modelaccess.model_of("bad id") is None


# --- task show and task list ---


def test_rows_show_the_task_model_and_the_running_one(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = default_wg(hub, account)
    task = tool.run("task", "create", "--wg", wg, "--text", "Fix it", "--model", OPUS)[1]["task_id"]
    plain = new_task(tool, wg)
    session = uuid7()
    hub.tasks[task]["task"]["main_session_id"] = session
    running = {"session_id": session, "state": "working", "device_id": None, "vm_id": None, "model_id": SONNET}
    hub.tasks[task]["sessions"] = [{"session": running}]
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["task"]["model_id"] == OPUS
    assert shown["main_session"]["model_id"] == SONNET
    # a malformed model of the hub counts as none
    hub.tasks[task]["sessions"] = [{"session": {**running, "model_id": "bad id"}}]
    assert tool.run("task", "show", "--task", task)[1]["main_session"]["model_id"] is None
    listed = {row["task_id"]: row["model_id"] for row in tool.run("task", "list", "--wg", wg)[1]["tasks"]}
    assert listed == {task: OPUS, plain: None}
    overview = tool.run("task", "list", "--org", org)[1]
    assert {row["task_id"]: row["model_id"] for row in overview["tasks"]} == {task: OPUS, plain: None}


# --- models ---


def test_models_prints_the_hubs_list(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(hub, account)
    code, empty = tool.run("models")
    assert code == 0, empty
    assert empty == {
        "ok": True,
        "org_id": org,
        "default": {"model_access": "subscription", "model_id": None},
        "models": [],
        "withheld": [],
    }
    model_access(hub).models[org] = ANSWER
    code, shown = tool.run("models", "--org", org)
    assert code == 0, shown
    assert shown["default"] == {"model_access": "subscription", "model_id": SONNET}
    assert [row["model_id"] for row in shown["models"]] == [OPUS, "claude-fable-5"]
    opus, fable = shown["models"]
    assert {key: opus[key] for key in ("label", "retires", "available", "context_window", "max_output")} == {
        "label": "Opus 5.5",
        "retires": None,
        "available": True,
        "context_window": 1000000,
        "max_output": 128000,
    }
    assert opus["price_per_mtok"] == PRICES
    assert [(a["kind"], a["available"], a["reason"], a["until"], a["text"]) for a in opus["access"]] == [
        ("subscription", True, None, None, "your own Claude subscription: offered now"),
        (
            "operator",
            False,
            "quota_used_up",
            LATER,
            f"the organization's Claude subscriptions: its quota for this model is used up until {LATER}",
        ),
        (
            "api_key",
            False,
            "no_access",
            None,
            "your own Anthropic API key: you have no such access for tasks of this organization",
        ),
        ("platform", False, "not_offered", None, "DFX access over OpenRouter: does not offer this model"),
        (
            "operator",
            False,
            "quota_used_up",
            None,
            "the organization's Claude subscriptions: its quota for this model is used up",
        ),
        ("platform", False, None, None, "DFX access over OpenRouter: not offered now"),
        (
            "api_key",
            False,
            "not_preferred",
            None,
            "your own Anthropic API key: your model access setting does not use it for your tasks",
        ),
        (
            "platform",
            False,
            "dfx_setting",
            None,
            "DFX access over OpenRouter: your settings for DFX access do not use it for your tasks now",
        ),
    ]
    assert (fable["retires"], fable["available"], fable["access"]) == ("2027-06-01", False, [])
    # the hub's result for a picker, as the hub names it (KONZEPT E-58)
    assert [(row["state"], row["until"], row["selectable"]) for row in (opus, fable)] == [
        ("available", None, True),
        ("quota_used_up", LATER, True),
    ]
    assert (fable["context_window"], fable["max_output"], fable["price_per_mtok"]) == (None, None, None)
    assert shown["withheld"] == [
        {
            "model_id": "claude-mythos-1",
            "label": "Mythos",
            "reason": "verified_organizations_only",
            "text": "the provider offers it only to organizations it verified",
        },
        {
            "model_id": "claude-opus-4-1",
            "label": "Opus 4.1",
            "reason": "retired",
            "text": "the provider no longer serves it",
        },
    ]
    # members only; malformed IDs; several organizations need --org
    assert tool.run("models", "--org", uuid7())[1]["hub_error"] == "not_found"
    assert tool.run("models", "--org", "x")[1]["error"] == "invalid_argument"
    other, _bob, team, _wg = reader(tool, hub, tmp_path)
    assert other.run("models", "--org", org)[1]["hub_error"] == "not_found"
    ambiguous = tool.run("models")[1]
    assert (ambiguous["reason"], set(ambiguous["orgs"])) == ("org_ambiguous", {org, team})
    assert tool.run("models", "--org", team)[1]["org_id"] == team


def test_models_show_the_family_of_each_model(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1027: a hub with `multi_agent` on names the provider family of every model and lists the relayed families'
    models (`org-models.response.json`); the tool shows each model's family, null where the hub names none or a
    malformed one."""
    org = private_org(hub, account)
    relayed = {
        **MODEL,
        "provider_family": "openai",
        "model_id": "gpt-5.2-codex",
        "label": "gpt-5.2-codex",
        "context_window": 400000,
        "max_output": None,
        "price_per_mtok": None,
        "available": False,
        "state": "no_access",
        "selectable": False,
        "access": [
            {"kind": kind, "available": False, "reason": reason, "until": None}
            for kind, reason in (
                ("subscription", "not_offered"),
                ("operator", "not_offered"),
                ("api_key", "no_access"),
                ("platform", "not_offered"),
            )
        ],
    }
    model_access(hub).models[org] = {
        **ANSWER,
        "models": [
            {**MODEL, "provider_family": "claude"},
            relayed,
            {**MODEL, "model_id": "claude-x-1", "provider_family": "Not a family!"},
            {**MODEL, "model_id": "claude-x-2"},
        ],
    }
    code, shown = tool.run("models", "--org", org)
    assert code == 0, shown
    assert [(row["model_id"], row["provider_family"]) for row in shown["models"]] == [
        (OPUS, "claude"),
        ("gpt-5.2-codex", "openai"),
        ("claude-x-1", None),
        ("claude-x-2", None),
    ]
    codex = shown["models"][1]
    assert (codex["context_window"], codex["max_output"], codex["price_per_mtok"]) == (400000, None, None)
    assert (codex["state"], codex["selectable"]) == ("no_access", False)
    # the accesses of a model are its provider's, in the same words for every provider
    assert [a["text"] for a in codex["access"]] == [
        "your own ChatGPT subscription: does not offer this model",
        "the organization's ChatGPT subscriptions: does not offer this model",
        "your own OpenAI API key: you have no such access for tasks of this organization",
        "DFX access over OpenRouter: does not offer this model",
    ]
    assert not any("Anthropic" in a["text"] or "Claude" in a["text"] for a in codex["access"])
    # with its family named or not
    for row in (shown["models"][0], shown["models"][3]):
        assert [a["text"].split(":")[0] for a in row["access"]][:4] == [
            "your own Claude subscription",
            "the organization's Claude subscriptions",
            "your own Anthropic API key",
            "DFX access over OpenRouter",
        ]
    assert modelaccess.access_text("api_key", "openrouter") == "your own Anthropic API key"
    assert modelaccess.access_text("api_key", "google") == "your own Google API key"
    assert modelaccess.access_text("operator", "openrouter") == "the organization's Claude subscriptions"
    assert modelaccess.access_text("operator", "google") == "the organization's Google subscriptions"
    assert modelaccess.access_text("platform", "google") == "DFX access over OpenRouter"


def test_models_show_the_hubs_result_for_a_task_without_a_pinned_combination(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """`unpinned` of a model that only DFX access runs (ADR-1027, amendment of 2026-12-31): the model's own result
    says what a new task gets, which the model pins to DFX access; a task without a combination walks its owner's
    settings, and the hub names the result for it. The tool shows it as the hub sends it and leaves a row with a
    malformed one out; a model without it shows none."""
    org = private_org(hub, account)
    dfx = {**MODEL, "provider_family": "openrouter"}
    barred = {"state": "dfx_setting", "until": None, "selectable": False}
    waiting = {**barred, "state": "quota_used_up", "until": LATER}
    model_access(hub).models[org] = {
        **ANSWER,
        "models": [
            MODEL,
            {**dfx, "model_id": "deepseek/deepseek-v4.1-flash-1214", "unpinned": barred},
            {**dfx, "model_id": "deepseek/deepseek-v4-pro", "unpinned": waiting},
            {**dfx, "model_id": "deepseek/x-1", "unpinned": "x"},
            {**dfx, "model_id": "deepseek/x-2", "unpinned": {**barred, "state": "tired"}},
            {**dfx, "model_id": "deepseek/x-3", "unpinned": {**barred, "selectable": "no"}},
            {**dfx, "model_id": "deepseek/x-4", "unpinned": {**barred, "until": "soon"}},
        ],
    }
    code, shown = tool.run("models", "--org", org)
    assert code == 0, shown
    plain, flash, pro = shown["models"]
    assert "unpinned" not in plain
    assert (flash["state"], flash["selectable"], flash["unpinned"]) == ("available", True, barred)
    assert pro["unpinned"]["state"] == "quota_used_up"
    assert pro["unpinned"]["until"] == shown["models"][0]["access"][1]["until"]  # the same form of a time


def test_models_show_when_the_hub_computed_the_list(tool: Tool, hub: HubFake, account: User) -> None:
    """`computed_at` (ADR-5092): the hub stores the list before it is asked for and names the time of its computation,
    which the tool shows as it is; while the hub has stored none for the caller the time is null and a note says so; a
    hub of an older release names none, and the tool shows none."""
    org = private_org(hub, account)
    model_access(hub).models[org] = ANSWER
    assert "computed_at" not in tool.run("models", "--org", org)[1]
    model_access(hub).models[org] = {**ANSWER, "computed_at": LATER}
    shown = tool.run("models", "--org", org)[1]
    assert (shown["computed_at"], "note" in shown) == (LATER, False)
    model_access(hub).models[org] = {**ANSWER, "models": [], "withheld": [], "computed_at": None}
    code, none = tool.run("models", "--org", org)
    assert (code, none["computed_at"], none["models"]) == (0, None, [])
    assert none["note"] == "the hub has not stored the list of models for you yet: ask again in a moment"


def test_models_refuses_an_answer_without_its_form(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    broken_answers: list[dict[str, Any]] = [
        {**ANSWER, "default": None},
        {**ANSWER, "models": "x"},
        {**ANSWER, "withheld": None},
        {**ANSWER, "default": {"model_access": 5, "model_id": None}},
        {**ANSWER, "default": {"model_access": "subscription", "model_id": "bad id"}},
        {**ANSWER, "computed_at": "soon"},
        {**ANSWER, "computed_at": 7},
    ]
    for broken in broken_answers:
        model_access(hub).models[org] = copy.deepcopy(broken)
        assert tool.run("models", "--org", org)[1]["reason"] == "response_invalid", broken


def test_models_without_an_organization() -> None:
    class Alone:
        def me(self) -> dict[str, Any]:
            return {"orgs": []}

    with pytest.raises(PlatformError) as refused:
        modelaccess.org_models(Alone(), None)  # type: ignore[arg-type]
    assert refused.value.code == "no_org"


def test_a_model_of_another_program_on_a_pinned_task_names_a_new_task_as_the_way_out() -> None:
    """`409 combination_fixed` (ADR-1027): a task keeps its program for both programs alike, so the refusal of `task
    model` names its reason and, in `next`, a new task with that model as the way out."""
    error = hub_module.refused("combination_fixed", 409, None, {"pointers": ["/model_id"]})
    assert (error.fields["hub_error"], error.fields["reason"]) == ("combination_fixed", "combination_fixed")
    shown = str(error.to_json()["next"])
    assert "task create" in shown
    assert "--model" in shown


@each_kind()
@pytest.mark.parametrize("access", ["subscription", "operator", "api_key"])
def test_an_access_is_named_by_its_provider(access: str, subscription_kind: str) -> None:
    entry, first = BY_KIND[subscription_kind], SUBSCRIPTIONS[0]
    text = modelaccess.access_text(access, entry.family)
    # a subscription by its own name, an API key by the company that issues it
    name, same = (entry.company, first.company) if access == "api_key" else (entry.name, first.name)
    assert name in text
    assert text.replace(name, same) == modelaccess.access_text(access, first.family)
