"""The agent tool's automation commands (ADR-906 section 8; work package WM-14; `agent_platform.automation`) against a
scripted hub: the requests each command sends, the sealed name and description, profiles that are locked or out of
form, arguments out of form, answers out of form and lists over several pages."""

from __future__ import annotations

import argparse
import functools
import json
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_hub.automation import catalog, store
from agent_platform import automation, issuetypes, taskhistory
from agent_platform import work as platform_work
from agent_platform.account import Account
from agent_platform.cli import build_parser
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
        expected_version=3,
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
        "expected_version": 3,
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
    assert sent["expected_version"] == 0  # a new rule: no read before the save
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
        ({"name": "X", "expected_version": -1}, "expected_version"),
        ({"name": "X", "expected_version": 2**31}, "expected_version"),
    ],
)
def test_arguments_out_of_form(monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], reason: str) -> None:
    _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
    assert _refused(lambda: automation.rule_save(hub, ORG, **options)) == ("invalid_argument", reason)  # type: ignore[arg-type]


def test_a_description_alone_keeps_the_stored_name(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [{"ref": RULE, "body": {"name": "Done"}}])
    hub = Hub(
        {
            "GET /v1/orgs/": {"rule": {"rule_id": RULE, "version": 1}},
            "PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}},
        }
    )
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


def test_the_list_prints_the_hub_s_figures_and_full_as_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automation list` names the figures and `full` of the hub's first page, never a count of its own rows; a hub of
    before them names none (null)."""
    _events(monkeypatch, [])
    figures = {"enabled": 7, "disabled": 2, "archived": 30, "live": 9}
    pages = iter(
        [
            {
                "rules": [{"rule_id": RULE}],
                "next_before": RULE,
                "figures": figures,
                "full": True,
                "full_reason": "stored",
            },
            {"rules": [{"rule_id": OTHER}], "next_before": None, "figures": figures, "full": True, "full_reason": "x"},
        ]
    )
    found = automation.rule_list(Hub({"GET /v1/orgs/": lambda _body: next(pages)}), ORG)  # type: ignore[arg-type]
    assert (found["figures"], found["full"], found["full_reason"], len(found["rules"])) == (figures, True, "stored", 2)
    for reason in ("live", None):
        full = reason is not None
        page: dict[str, Any] = {
            "rules": [],
            "next_before": None,
            "figures": figures,
            "full": full,
            "full_reason": reason,
        }
        assert automation.rule_list(Hub({"GET /v1/orgs/": page}), ORG)["full_reason"] == reason  # type: ignore[arg-type]
    # a reason out of form is no reason the tool repeats
    odd: dict[str, Any] = {
        "rules": [],
        "next_before": None,
        "figures": figures,
        "full": True,
        "full_reason": "archived",
    }
    assert automation.rule_list(Hub({"GET /v1/orgs/": odd}), ORG)["full_reason"] is None  # type: ignore[arg-type]
    older = Hub({"GET /v1/orgs/": {"rules": [{"rule_id": RULE}], "next_before": None}})
    found = automation.rule_list(older, ORG)  # type: ignore[arg-type]
    assert (found["figures"], found["full"], found["full_reason"]) == (None, None, None)


def test_the_list_prints_the_hub_s_number_of_live_rules_and_null_from_a_hub_of_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`automation list` names the hub's number of the scope's live rules (`figures.live`) as given, and null from a hub
    of before that number or with one out of form - never the sum of the switched-on and switched-off rules."""
    _events(monkeypatch, [])
    told = {"enabled": 7, "disabled": 2, "archived": 30}

    def listed(figures: dict[str, Any]) -> Any:
        page: dict[str, Any] = {"rules": [], "next_before": None, "figures": figures}
        page.update(full=False, full_reason=None)
        return automation.rule_list(Hub({"GET /v1/orgs/": page}), ORG)["figures"]  # type: ignore[arg-type]

    assert listed({**told, "live": 345}) == {**told, "live": 345}
    assert listed(told) == {**told, "live": None}
    for edge in (0, 2001):
        assert listed({**told, "live": edge}) == {**told, "live": edge}
    for odd in (-1, 2002, 1.5, "9", True, None):
        assert listed({**told, "live": odd}) == {**told, "live": None}


def test_each_figure_is_bounded_as_the_contract_bounds_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every figure of `automation list` is a count from 0 to the contract's maximum, the hub's `STORED_MAX` + 1 (its
    count reads at most that many rows); one out of form is null, the other figures stay as the hub names them."""
    contract = Path(__file__).resolve().parents[3] / "contracts" / "api" / "org-rules.response.json"
    schema = json.loads(contract.read_text(encoding="utf-8"))
    bounds = schema["properties"]["figures"]["properties"]
    assert automation.FIGURE_MAX == store.STORED_MAX + 1
    assert {name: bounds[name]["maximum"] for name in automation.FIGURES} == dict.fromkeys(
        ("enabled", "disabled", "archived", "live"), automation.FIGURE_MAX
    )
    _events(monkeypatch, [])
    told = {"enabled": 7, "disabled": 2, "archived": 30, "live": 9}

    def listed(figures: dict[str, Any]) -> Any:
        page: dict[str, Any] = {"rules": [], "next_before": None, "figures": figures}
        page.update(full=False, full_reason=None)
        return automation.rule_list(Hub({"GET /v1/orgs/": page}), ORG)["figures"]  # type: ignore[arg-type]

    for name in ("enabled", "disabled", "archived"):
        for edge in (0, 2001):
            assert listed({**told, name: edge}) == {**told, name: edge}
        for odd in (-1, 2002, 1.5, "9", True, None):
            assert listed({**told, name: odd}) == {**told, name: None}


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


def test_the_runs_stop_after_their_most_pages_with_the_first_page_s_total(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automation runs` against a hub that names a next page on every page reads `PAGES_MAX` pages, no further, keeps
    the `total` of the first page and returns only the runs of the pages it read."""
    monkeypatch.setattr(automation, "PAGES_MAX", 2)
    served = iter(range(100))

    def page(_body: Any) -> dict[str, Any]:
        number = next(served)
        return {"runs": [{"run_id": f"r{number}"}], "next_before": f"r{number}", "total": 345 + number}

    hub = Hub({"GET /v1/orgs/": page})
    found = automation.rule_runs(hub, ORG, RULE, TOPIC)  # type: ignore[arg-type]
    assert ([item["run_id"] for item in found["runs"]], found["total"]) == (["r0", "r1"], 345)
    assert [call[1] for call in hub.calls] == [
        f"/v1/orgs/{ORG}/rules/{RULE}/runs?workgroup={TOPIC}&limit=200",
        f"/v1/orgs/{ORG}/rules/{RULE}/runs?workgroup={TOPIC}&limit=200&before=r0",
    ]


def test_a_save_without_a_name_or_a_description_seals_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
    automation.rule_save(hub, ORG, rule=RULE, trigger="task_created", actions=['{"kind": "offer"}'], expected_version=2)  # type: ignore[arg-type]
    assert (posted, [call[0] for call in hub.calls]) == ([], ["PUT"])


def test_a_replace_without_a_version_reads_the_rules_version_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automation save --rule` without `--expected-version` names the version the hub answers right before the save;
    an answer without a version in form refuses before anything is written."""
    _events(monkeypatch, [])
    hub = Hub(
        {
            "GET /v1/orgs/": {"rule": {"rule_id": RULE, "version": 7}},
            "PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}},
        }
    )
    automation.rule_save(hub, ORG, rule=RULE, trigger="task_created", actions=['{"kind": "offer"}'])  # type: ignore[arg-type]
    assert [(call[0], call[1]) for call in hub.calls] == [
        ("GET", f"/v1/orgs/{ORG}/rules/{RULE}"),
        ("PUT", f"/v1/orgs/{ORG}/rules/{RULE}"),
    ]
    assert hub.calls[-1][2]["expected_version"] == 7
    for version in (None, True, "7", -1, 2**31):
        broken: Any = Hub({"GET /v1/orgs/": {"rule": {"rule_id": RULE, "version": version}}})
        refused = _refused(
            functools.partial(
                automation.rule_save, broken, ORG, rule=RULE, trigger="task_created", actions=['{"kind": "offer"}']
            )
        )
        assert refused[1] == "response_invalid"
        assert [call[0] for call in broken.calls] == ["GET"]


def test_a_version_conflict_of_the_hub_seals_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's 409 `version_conflict` reaches the caller as the hub's refusal; the name is not sealed then."""
    posted = _events(monkeypatch, [])

    def refused(_body: Any) -> Any:
        raise PlatformError("hub_refused", hub_error="version_conflict", detail={"expected": 4})

    hub = Hub({"PUT /v1/orgs/": refused})
    with pytest.raises(PlatformError) as failed:
        automation.rule_save(
            hub,  # type: ignore[arg-type]
            ORG,
            rule=RULE,
            expected_version=3,
            trigger="task_created",
            actions=['{"kind": "offer"}'],
            name="Late",
        )
    assert failed.value.fields.get("hub_error") == "version_conflict"
    assert posted == []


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


def test_a_switch_sends_the_switch_alone_with_its_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automation switch` sends `{enabled, expected_version}` alone: the version given, else the one read right before
    the switch; a version out of form refuses before anything is sent."""
    _events(monkeypatch, [])
    hub = Hub(
        {
            "GET /v1/orgs/": {"rule": {"rule_id": RULE, "version": 4}},
            "POST /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, "state": "enabled" if body["enabled"] else "x"}},
        }
    )
    found = automation.rule_switch(hub, ORG, RULE, enabled=True, expected_version=3)  # type: ignore[arg-type]
    assert found["rule"]["state"] == "enabled"
    assert hub.calls == [("POST", f"/v1/orgs/{ORG}/rules/{RULE}/switch", {"enabled": True, "expected_version": 3})]
    automation.rule_switch(hub, ORG, RULE, enabled=False)  # type: ignore[arg-type]
    assert [(call[0], call[2]) for call in hub.calls[1:]] == [
        ("GET", None),
        ("POST", {"enabled": False, "expected_version": 4}),
    ]
    for version in (0, 2**31):
        nothing: Any = Hub({})
        refused = _refused(
            functools.partial(automation.rule_switch, nothing, ORG, RULE, enabled=True, expected_version=version)
        )
        assert refused == ("invalid_argument", "expected_version")
        assert nothing.calls == []


def test_the_rule_version_bound_is_the_hubs() -> None:
    """The tool bounds a rule's version as the hub's table and the contract do (1,000,000), not as a topic's list
    (`agent_platform.issuetypes.VERSION_MAX`, 2,147,483,647), which stays separate."""
    assert automation.VERSION_MAX == store.VERSION_MAX == 1_000_000
    assert issuetypes.VERSION_MAX == 2**31 - 1
    for name in ("org-rule-put.request.json", "org-rule-switch.request.json"):
        schema = json.loads((Path(__file__).parents[3] / "contracts" / "api" / name).read_text(encoding="utf-8"))
        assert schema["properties"]["expected_version"]["maximum"] == automation.VERSION_MAX


def test_a_given_version_outside_the_rule_bound_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automation save` takes 0 (a new rule) to 1,000,000 and `automation switch` 1 to 1,000,000: each boundary is
    sent as given, one beyond it refuses before any request."""
    _events(monkeypatch, [])
    for version, sent in ((-1, False), (0, True), (1, True), (1_000_000, True), (1_000_001, False), (2**31 - 1, False)):
        hub: Any = Hub({"PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}}})
        work = functools.partial(
            automation.rule_save,
            hub,
            ORG,
            rule=RULE,
            trigger="task_created",
            actions=['{"kind": "offer"}'],
            expected_version=version,
        )
        if sent:
            work()
            assert [(call[0], call[2]["expected_version"]) for call in hub.calls] == [("PUT", version)]
        else:
            assert _refused(work) == ("invalid_argument", "expected_version")
            assert hub.calls == []
    for version, sent in ((0, False), (1, True), (1_000_000, True), (1_000_001, False), (2**31 - 1, False)):
        hub = Hub({"POST /v1/orgs/": lambda body: {"rule": {"rule_id": RULE}}})
        work = functools.partial(automation.rule_switch, hub, ORG, RULE, enabled=True, expected_version=version)
        if sent:
            work()
            assert hub.calls == [
                ("POST", f"/v1/orgs/{ORG}/rules/{RULE}/switch", {"enabled": True, "expected_version": version})
            ]
        else:
            assert _refused(work) == ("invalid_argument", "expected_version")
            assert hub.calls == []


@pytest.mark.parametrize("command", ["save", "switch"])
def test_a_stored_rule_version_is_read_within_the_rule_bound(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """Without `--expected-version` both commands read the rule's version first: a stored rule holds 1 to 1,000,000
    (`automation_rule_version`), so 1 and 1,000,000 are sent and an answer of 0, 1,000,001 or another malformed value is
    `response_invalid` before anything is written."""
    _events(monkeypatch, [])

    def run(hub: Any) -> None:
        if command == "save":
            automation.rule_save(hub, ORG, rule=RULE, trigger="task_created", actions=['{"kind": "offer"}'])
        else:
            automation.rule_switch(hub, ORG, RULE, enabled=False)

    for version in (1, 1_000_000):
        hub: Any = Hub(
            {
                "GET /v1/orgs/": {"rule": {"rule_id": RULE, "version": version}},
                "PUT /v1/orgs/": lambda body: {"rule": {"rule_id": RULE, **body}},
                "POST /v1/orgs/": lambda body: {"rule": {"rule_id": RULE}},
            }
        )
        run(hub)
        assert [call[0] for call in hub.calls] == ["GET", "PUT" if command == "save" else "POST"]
        assert hub.calls[-1][2]["expected_version"] == version
    for broken in (0, 1_000_001, 2**31 - 1, -1, None, True, 1.0, "1"):
        hub = Hub({"GET /v1/orgs/": {"rule": {"rule_id": RULE, "version": broken}}})
        assert _refused(functools.partial(run, hub))[1] == "response_invalid"
        assert [call[0] for call in hub.calls] == ["GET"]
    for answer in ({"rule": {"rule_id": RULE}}, {"rule": None}, {}):
        hub = Hub({"GET /v1/orgs/": answer})
        assert _refused(functools.partial(run, hub))[1] == "response_invalid"
        assert [call[0] for call in hub.calls] == ["GET"]


def test_the_runs_print_the_hub_s_total_of_the_first_page_and_null_out_of_its_range() -> None:
    """`automation runs` names the hub's `total` of its first page as given, every page read; a total outside 0 to
    `RUNS_TOTAL_MAX` (the hub's bound + 1, the contract's `maximum`) or of another form, and none from a hub of before
    it, is null - never the number of runs the tool read."""
    pages = iter(
        [
            {"runs": [{"run_id": "a"}], "next_before": "a", "total": 345},
            {"runs": [{"run_id": "b"}], "next_before": None, "total": 346},
        ]
    )
    hub = Hub({"GET /v1/orgs/": lambda _body: next(pages)})
    found = automation.rule_runs(hub, ORG, RULE, TOPIC)  # type: ignore[arg-type]
    assert ([item["run_id"] for item in found["runs"]], found["total"]) == (["a", "b"], 345)
    assert "before=a" in hub.calls[1][1]
    for given, told in ((0, 0), (10_001, 10_001), (10_002, None), (-1, None), (1.5, None), ("9", None), (True, None),
                        (None, None)):  # fmt: skip
        hub = Hub({"GET /v1/orgs/": {"runs": [{"run_id": "a"}], "next_before": None, "total": given}})
        assert automation.rule_runs(hub, ORG, RULE, TOPIC)["total"] == told, given  # type: ignore[arg-type]
    hub = Hub({"GET /v1/orgs/": {"runs": [{"run_id": "a"}], "next_before": None}})
    assert automation.rule_runs(hub, ORG, RULE, TOPIC)["total"] is None  # type: ignore[arg-type]


def test_the_bound_of_the_runs_total_is_the_hub_s_and_the_contract_s() -> None:
    from agent_hub.automation import store  # noqa: PLC0415

    contract = Path(__file__).resolve().parents[3] / "contracts/api/org-rule-runs.response.json"
    maximum = json.loads(contract.read_text(encoding="utf-8"))["properties"]["total"]["maximum"]
    assert automation.RUNS_TOTAL_MAX == store.RUNS_TOTAL_MAX + 1 == maximum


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
    for name in ("catalog", "rule_list", "rule_show", "rule_save", "rule_switch", "rule_archive", "rule_runs",
                 "task_runs", "task_offers", "offer_answer"):  # fmt: skip
        monkeypatch.setattr(
            automation, name, lambda *args, _name=name, **options: called.append((_name, args[1:], options))
        )
    tree = _Tree()
    automation.register(tree)  # type: ignore[arg-type]
    assert len(wrapped) == len(tree.runs) == 10
    assert [key for key, writes in tree.writes.items() if writes] == [
        "automation save",
        "automation switch",
        "automation archive",
        "task offer-answer",
    ]
    save = {"rule": RULE, "template": None, "topic": TOPIC, "trigger": "task_created", "field": None,
            "where": None, "actor": None, "action": ['{"kind": "offer"}'], "disabled": True, "name": "N",
            "description": None, "expected_version": 5}  # fmt: skip
    args = argparse.Namespace(
        org=ORG, rule=RULE, topic=TOPIC, archived=True, workgroup=OTHER, task=TASK, offer=OFFER, answer="taken",
        state="off", **{key: value for key, value in save.items() if key not in ("rule", "topic")},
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
        ("rule_switch", (ORG, RULE), {"enabled": False, "expected_version": 5}),
        ("rule_archive", (ORG, RULE), {}),
        ("rule_runs", (ORG, RULE, OTHER), {}),
        ("task_runs", (TASK,), {}),
        ("task_offers", (TASK,), {}),
        ("offer_answer", (TASK, OFFER, "taken"), {}),
    ]


GUIDE = Path(__file__).resolve().parents[3] / "src" / "agent_platform" / "guide.md"
PLACES = {"<org_id>": ORG, "<topic_id>": TOPIC, "<rule_id>": RULE, "<wg_id>": OTHER, "<offer_id>": OFFER,
          "<template>": "pull_merged_task_done", "SEC-12": TASK}  # fmt: skip
"""The placeholders of the guide's examples and what a reader puts there (a task key is turned into its ID before a
command runs, `agent_platform.taskkeys`)."""
RUNS: dict[str, Callable[[Any, argparse.Namespace], Any]] = {
    "automation catalog": lambda hub, args: automation.catalog(hub, args.org),
    "automation list": lambda hub, args: automation.rule_list(hub, args.org, topic=args.topic, archived=args.archived),
    "automation show": lambda hub, args: automation.rule_show(hub, args.org, args.rule),
    "automation save": lambda hub, args: automation.rule_save(
        hub, args.org, rule=args.rule, template=args.template, topic=args.topic, trigger=args.trigger,
        field=args.field, where=args.where, actor=args.actor, actions=args.action, disabled=args.disabled,
        name=args.name, description=args.description, expected_version=args.expected_version,
    ),
    "automation switch": lambda hub, args: automation.rule_switch(
        hub, args.org, args.rule, enabled=args.state == "on", expected_version=args.expected_version
    ),
    "automation archive": lambda hub, args: automation.rule_archive(hub, args.org, args.rule),
    "automation runs": lambda hub, args: automation.rule_runs(hub, args.org, args.rule, args.workgroup),
    "task rule-runs": lambda hub, args: automation.task_runs(hub, args.task),
    "task offers": lambda hub, args: automation.task_offers(hub, args.task),
    "task offer-answer": lambda hub, args: automation.offer_answer(hub, args.task, args.offer, args.answer),
}  # fmt: skip
"""What each command runs with its parsed arguments, as `automation.register` wires it."""


def _examples() -> list[str]:
    """The guide's examples of the automation commands, each line as a reader copies it (without its comment)."""
    found = []
    for line in GUIDE.read_text(encoding="utf-8").splitlines():
        words = line.split("#", 1)[0].split()
        if words[:1] == ["agent-platform"] and " ".join(words[1:3]) in RUNS:
            found.append(line.split("   #", 1)[0].strip())
    return found


def test_the_guide_has_an_example_of_every_automation_command() -> None:
    assert {" ".join(shlex.split(example)[1:3]) for example in _examples()} == set(RUNS)


@pytest.mark.parametrize("example", _examples())
def test_every_example_of_the_guide_is_accepted_up_to_the_hub(monkeypatch: pytest.MonkeyPatch, example: str) -> None:
    """Each example of the guide, its placeholders filled in, parses with the tool's own parser and runs through the
    command's checks to its call of the hub; a rule it saves is one the hub's catalog takes (`catalog.parse`)."""
    _events(monkeypatch, [])
    words = shlex.split(example)
    for place, value in PLACES.items():
        words = [word.replace(place, value) for word in words]
    args = build_parser().parse_args(words[1:])
    template: dict[str, Any] = {"template": "pull_merged_task_done", "rule": catalog.TEMPLATES[1]["rule"]}
    sent: list[Any] = []

    def saved(body: Any) -> Any:
        sent.append(body)
        return {"rule": {"rule_id": RULE, **body}}

    hub = Hub(
        {
            "GET /v1/orgs/" + ORG + "/rule-catalog": {"catalog": {"templates": [template]}},
            "GET /v1/orgs/" + ORG + "/rules/" + RULE + "/runs": {"runs": [], "next_before": None},
            "GET /v1/orgs/" + ORG + "/rules?": {"rules": [], "next_before": None},
            "GET /v1/orgs/" + ORG + "/rules/": {"rule": {"rule_id": RULE, "version": 2}},
            "PUT /v1/orgs/": saved,
            "POST /v1/orgs/": {"rule": {"rule_id": RULE, "state": "archived"}},
            "GET /v1/tasks/": {"runs": [], "offers": [], "next_before": None},
            "POST /v1/tasks/": lambda body: {"offer": {"offer_id": OFFER, "state": body["answer"]}},
        }
    )
    RUNS[" ".join(words[1:3])](hub, args)
    assert hub.calls
    for body in sent:
        catalog.parse(body)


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
