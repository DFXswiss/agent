"""The agent tool's automation commands (ADR-906 section 8; work package WM-14; `agent_platform.automation`) against a
scripted hub: the requests each command sends, the sealed name and description, profiles that are locked or out of
form, arguments out of form, answers out of form and lists over several pages."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.automation import catalog
from agent_platform import automation, taskhistory
from agent_platform import work as platform_work
from agent_platform.account import Account
from agent_platform.errors import PlatformError

ORG = "0193a000-0000-7000-8000-000000000001"
RULE = "0193a000-0000-7000-8000-000000000091"
OTHER = "0193a000-0000-7000-8000-000000000092"
TASK = "0193a000-0000-7000-8000-000000000081"
OFFER = "0193a000-0000-7000-8000-000000000093"
TOPIC = "0193a000-0000-7000-8000-000000000094"


class Hub:
    """A scripted hub: path prefix -> answer (a callable gets the body)."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Any]] = []

    def keys(self, org: str) -> object:
        return object()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        for prefix, answer in self.answers.items():
            if f"{method} {path}".startswith(prefix):
                return answer(body) if isinstance(answer, Callable) else answer  # type: ignore[arg-type]
        raise AssertionError(f"{method} {path}")


def _events(monkeypatch: pytest.MonkeyPatch, opened: list[Any]) -> list[Any]:
    posted: list[Any] = []
    monkeypatch.setattr(automation, "scope_events", lambda _account, _org, _query: list(range(len(opened))))
    monkeypatch.setattr(automation, "open_item", lambda _account, _org, _scope, item, ring: opened[item])
    monkeypatch.setattr(automation, "seal", lambda _account, _org, _scope, kind, body, ref: (kind, body, ref))
    monkeypatch.setattr(automation, "post_event", lambda _account, event: posted.append(event))
    return posted


def _refused(work: Callable[[], Any]) -> tuple[str, Any]:
    with pytest.raises(PlatformError) as refused:
        work()
    return refused.value.code, refused.value.fields.get("reason")


def test_the_triggers_are_the_hubs() -> None:
    assert automation.TRIGGERS == catalog.TRIGGERS


def test_profiles_locked_unopened_or_out_of_form(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(
        monkeypatch,
        [
            None,
            {"ref": RULE, "locked": True, "body": None},
            {"ref": OTHER, "body": {"name": "R", "colour": "red"}},
            {"ref": TASK, "body": {"name": "x\ny"}},
            {"ref": OFFER, "body": {"name": "R", "description": ""}},
        ],
    )
    assert automation.profiles(Hub({}), ORG) == {RULE: None, OTHER: None, TASK: None, OFFER: None}  # type: ignore[arg-type]
    _events(monkeypatch, [{"ref": RULE, "body": {"name": "Done", "description": "Close it"}}])
    found = automation.profiles(Hub({}), ORG)  # type: ignore[arg-type]
    assert automation.named({"rule_id": RULE}, found) == {
        "rule_id": RULE,
        "name": "Done",
        "description": "Close it",
        "names_locked": False,
    }
    assert automation.named({"rule_id": OTHER}, {OTHER: None})["names_locked"] is True


def test_save_from_options_seals_the_name_and_sends_codes_only(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
    found = automation.rule_save(
        hub,  # type: ignore[arg-type]
        ORG,
        rule=RULE,
        topic=TOPIC,
        trigger="field_changed",
        field="urgency",
        where='{"field": "priority", "op": "=", "value": "urgent"}',
        actor="person",
        actions=['{"kind": "assign", "to": "actor"}'],
        disabled=True,
        name="Urgent to me",
        description="Assign an urgent task to whoever raised it",
    )
    ((method, path, body),) = hub.calls
    assert (method, path) == ("PUT", f"/v1/orgs/{ORG}/rules/{RULE}")
    assert body == {
        "trigger": {"kind": "field_changed", "field": "urgency"},
        "condition": {"where": {"field": "priority", "op": "=", "value": "urgent"}, "actor": "person"},
        "actions": [{"kind": "assign", "to": "actor"}],
        "topic_id": TOPIC,
        "enabled": False,
    }
    assert posted == [
        ("rule.profile", {"name": "Urgent to me", "description": "Assign an urgent task to whoever raised it"}, RULE)
    ]
    assert found["rule"]["rule_id"] == RULE


def test_save_from_a_template_of_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    template: dict[str, Any] = {"template": "pull_merged_task_done", "rule": catalog.TEMPLATES[1]["rule"]}
    hub = Hub(
        {
            "GET /v1/orgs/": {"catalog": {"templates": [template]}},
            "PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}},
        }
    )
    automation.rule_save(hub, ORG, template="pull_merged_task_done", name="Done")  # type: ignore[arg-type]
    sent = hub.calls[-1][2]
    assert sent["trigger"] == {"kind": "pull_merged"}
    assert sent["enabled"] is True
    assert _refused(lambda: automation.rule_save(hub, ORG, template="nope", name="X")) == (  # type: ignore[arg-type]
        "invalid_argument",
        "template_unknown",
    )


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({}, "rule_name_required"),
        ({"name": "X"}, "rule_needs_trigger_and_action"),
        ({"name": "X", "trigger": "task_created", "actions": ["{"]}, "json_invalid"),
        ({"name": "X", "trigger": "task_created", "actions": ["[" * 100000]}, "json_invalid"),
        ({"name": "x\ny", "trigger": "task_created", "actions": ['{"kind": "offer"}']}, "rule_name"),
        (
            {"name": "X", "description": "", "trigger": "task_created", "actions": ['{"kind": "offer"}']},
            "rule_description",
        ),
    ],
)
def test_arguments_out_of_form(monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], reason: str) -> None:
    _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
    assert _refused(lambda: automation.rule_save(hub, ORG, **options)) == ("invalid_argument", reason)  # type: ignore[arg-type]


def test_a_description_alone_keeps_the_stored_name(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [{"ref": RULE, "body": {"name": "Done"}}])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
    automation.rule_save(
        hub,  # type: ignore[arg-type]
        ORG,
        rule=RULE,
        trigger="task_created",
        actions=['{"kind": "offer"}'],
        description="Offer an agent",
    )
    assert posted == [("rule.profile", {"name": "Done", "description": "Offer an agent"}, RULE)]
    _events(monkeypatch, [])
    assert _refused(
        lambda: automation.rule_save(
            hub,  # type: ignore[arg-type]
            ORG,
            rule=RULE,
            trigger="task_created",
            actions=['{"kind": "offer"}'],
            description="Offer an agent",
        )
    ) == ("invalid_argument", "rule_name_required")


def test_lists_follow_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    pages = iter(
        [
            {"rules": [{"rule_id": RULE}], "next_before": RULE},
            {"rules": [{"rule_id": OTHER}], "next_before": None},
        ]
    )
    hub = Hub({"GET /v1/orgs/": lambda _body: next(pages)})
    found = automation.rule_list(hub, ORG, topic=TOPIC, archived=True)  # type: ignore[arg-type]
    assert [item["rule_id"] for item in found["rules"]] == [RULE, OTHER]
    assert f"topic={TOPIC}" in hub.calls[0][1]
    assert "archived=true" in hub.calls[0][1]
    assert f"before={RULE}" in hub.calls[1][1]
    runs = iter([{"runs": [{"run_id": "a"}], "next_before": "a"}, {"runs": [{"run_id": "b"}], "next_before": None}])
    hub = Hub({"GET /v1/": lambda _body: next(runs)})
    assert [item["run_id"] for item in automation.task_runs(hub, TASK)["runs"]] == ["a", "b"]  # type: ignore[arg-type]


def test_lists_stop_after_their_most_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hub that always names a next page is read `PAGES_MAX` pages far, no further; a list without filters names
    none."""
    _events(monkeypatch, [])
    monkeypatch.setattr(automation, "PAGES_MAX", 2)
    hub = Hub({"GET /v1/orgs/": {"rules": [{"rule_id": RULE}], "next_before": RULE}})
    assert [item["rule_id"] for item in automation.rule_list(hub, ORG)["rules"]] == [RULE, RULE]  # type: ignore[arg-type]
    assert [call[1] for call in hub.calls] == [
        f"/v1/orgs/{ORG}/rules?limit=200",
        f"/v1/orgs/{ORG}/rules?limit=200&before={RULE}",
    ]
    hub = Hub({"GET /v1/tasks/": {"offers": [{"offer_id": OFFER}], "next_before": OFFER}})
    assert automation.task_offers(hub, TASK)["offers"] == [{"offer_id": OFFER}] * 2  # type: ignore[arg-type]
    assert len(hub.calls) == 2


def test_a_save_without_a_name_or_a_description_seals_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
    automation.rule_save(hub, ORG, rule=RULE, trigger="task_created", actions=['{"kind": "offer"}'])  # type: ignore[arg-type]
    assert (posted, [call[0] for call in hub.calls]) == ([], ["PUT"])


def test_show_archive_runs_offers_and_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub(
        {
            "GET /v1/orgs/" + ORG + "/rule-catalog": {"catalog": {"triggers": []}},
            "GET /v1/orgs/" + ORG + "/rules/" + RULE + "/runs": {"runs": [], "next_before": None},
            "GET /v1/orgs/" + ORG + "/rules/": {"rule": {"rule_id": RULE}},
            "POST /v1/orgs/": {"rule": {"rule_id": RULE, "state": "archived"}},
            "GET /v1/tasks/": {"offers": [{"offer_id": OFFER}], "next_before": None},
            "POST /v1/tasks/": lambda body: {"offer": {"offer_id": OFFER, "state": body["answer"]}},
        }
    )
    assert automation.catalog(hub, ORG)["catalog"] == {"triggers": []}  # type: ignore[arg-type]
    assert automation.rule_show(hub, ORG, RULE)["rule"]["rule_id"] == RULE  # type: ignore[arg-type]
    assert automation.rule_archive(hub, ORG, RULE)["rule"]["state"] == "archived"  # type: ignore[arg-type]
    assert automation.rule_runs(hub, ORG, RULE, TOPIC)["runs"] == []  # type: ignore[arg-type]
    assert f"workgroup={TOPIC}" in next(call for call in hub.calls if "/runs" in call[1])[1]
    assert automation.task_offers(hub, TASK)["offers"] == [{"offer_id": OFFER}]  # type: ignore[arg-type]
    assert automation.offer_answer(hub, TASK, OFFER, "dismissed")["offer"]["state"] == "dismissed"  # type: ignore[arg-type]
    assert hub.calls[-1][1] == f"/v1/tasks/{TASK}/offers/{OFFER}/answer"


def test_an_answer_out_of_form_is_response_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub({"GET /v1/orgs/": {"rule": "no object"}})
    assert _refused(lambda: automation.rule_show(hub, ORG, RULE))[1] == "response_invalid"  # type: ignore[arg-type]


class _Tree:
    """A stand-in of the command tree that keeps each command's work and whether it is registered as writing."""

    def __init__(self) -> None:
        self.runs: dict[str, Any] = {}
        self.writes: dict[str, bool] = {}

    def group(self, name: str, _help: str) -> str:
        return name

    def command(self, group: str, name: str, run: Any, _text: str, *, writes: bool = False, **_options: Any) -> Any:
        self.runs[f"{group} {name}"] = run
        self.writes[f"{group} {name}"] = writes
        return self

    def add_argument(self, *_args: Any, **_options: Any) -> None:
        return None


def test_every_command_runs_its_function_with_its_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each command asks the hub's switch (`work.command`), reads within `cached_reads` and calls its function with
    the parsed arguments."""
    wrapped: list[str] = []

    def command(work: Any) -> Any:
        wrapped.append("work")
        return work

    monkeypatch.setattr(platform_work, "command", command)
    monkeypatch.setattr(Account, "reading", staticmethod(lambda work: work))
    called: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    for name in ("catalog", "rule_list", "rule_show", "rule_save", "rule_archive", "rule_runs", "task_runs",
                 "task_offers", "offer_answer"):  # fmt: skip
        monkeypatch.setattr(
            automation, name, lambda *args, _name=name, **options: called.append((_name, args[1:], options))
        )
    tree = _Tree()
    automation.register(tree)  # type: ignore[arg-type]
    assert len(wrapped) == len(tree.runs) == 9
    assert [key for key, writes in tree.writes.items() if writes] == [
        "automation save",
        "automation archive",
        "task offer-answer",
    ]
    save = {"rule": RULE, "template": None, "topic": TOPIC, "trigger": "task_created", "field": None,
            "where": None, "actor": None, "action": ['{"kind": "offer"}'], "disabled": True, "name": "N",
            "description": None}  # fmt: skip
    args = argparse.Namespace(
        org=ORG, rule=RULE, topic=TOPIC, archived=True, workgroup=OTHER, task=TASK, offer=OFFER, answer="taken",
        **{key: value for key, value in save.items() if key not in ("rule", "topic")},
    )  # fmt: skip
    for run in tree.runs.values():
        run(object(), args, None)
    assert called == [
        ("catalog", (ORG,), {}),
        ("rule_list", (ORG,), {"topic": TOPIC, "archived": True}),
        ("rule_show", (ORG, RULE), {}),
        (
            "rule_save",
            (ORG,),
            {**{key: value for key, value in save.items() if key != "action"}, "actions": save["action"]},
        ),
        ("rule_archive", (ORG, RULE), {}),
        ("rule_runs", (ORG, RULE, OTHER), {}),
        ("task_runs", (TASK,), {}),
        ("task_offers", (TASK,), {}),
        ("offer_answer", (TASK, OFFER, "taken"), {}),
    ]


def test_the_history_names_the_rule_of_a_change() -> None:
    join = taskhistory.Join.__new__(taskhistory.Join)
    join.state = type("State", (), {"principals": {}})()
    join.people = {}
    row = {"actor_kind": "hub", "actor_id": None, "detail": {"status": "completed", "rule_id": RULE, "run_id": OFFER}}
    assert join.audit_actor(row) == {
        "actor_id": None,
        "actor_kind": "hub",
        "actor": None,
        "by_agent": False,
        "rule_id": RULE,
        "run_id": OFFER,
    }
    plain = {"actor_kind": "user", "actor_id": TASK, "detail": {"status": "completed"}}
    assert "rule_id" not in join.audit_actor(plain)
    assert json.dumps(join.audit_actor(plain))
