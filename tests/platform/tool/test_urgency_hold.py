"""The urgency hold in the agent tool (ADR-1148 section 7) against the hub double: `task show` names the hub's open
hold with its sentence and the command that lifts it, `subscriptions summary` how many tasks the rule holds now per
organization with the thresholds, and the window says the situation `blocked/urgency_hold` in words. The tool shows the
hub's figures as they are; without the fields (the switch off, an older hub) or with a malformed one it prints nothing
of them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import urgencyhold, window
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.subscriptions import state_of
from .hubfake import HubFake, User
from .seeding import default_wg, new_task
from .summary_stubs import ANSWER, seed

SESSION = "0193002d-0000-7000-8000-0000000000c1"
SINCE = "2026-12-14T09:00:00.000Z"
MEASURED = "2026-12-14T09:58:00.000Z"
ORG_A, ORG_Z = "01930001-0000-7000-8000-000000000001", "01930001-0000-7000-8000-0000000000a1"
"""The organizations of the contract fixture `subscriptions-summary.response/valid/urgency-holds.json`."""
ORG_B = "0193002d-0000-7000-8000-0000000000d2"
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api"


def _hold(**changed: Any) -> dict[str, Any]:
    return {
        "session_id": SESSION,
        "urgency": "normal",
        "threshold": 6,
        "variant": "general",
        "held_since": SINCE,
        "figure": {"free_percent": 4.25, "measured_at": MEASURED},
        **changed,
    }


def _show(tool: Tool, hub: HubFake, account: User, hold: object = None, *, absent: bool = False) -> dict[str, Any]:
    task = new_task(tool, default_wg(hub, account), "Held")
    if not absent:
        hub.tasks[task]["urgency_hold"] = hold
    code, shown = tool.run("task", "show", "--task", task)
    assert code == 0, shown
    return {"task_id": task, **shown}


def test_task_show_names_the_hold_with_the_figure_and_the_command(tool: Tool, hub: HubFake, account: User) -> None:
    shown = _show(tool, hub, account, _hold())
    task = shown["task_id"]
    command = f"agent-platform task edit --task {task} --urgency urgent"
    assert shown["urgency_hold"] == {
        "session_id": SESSION,
        "urgency": "normal",
        "threshold": 6,
        "variant": "general",
        "held_since": SINCE,
        "figure": {"free_percent": 4.25, "measured_at": MEASURED},
        "raise": command,
        "text": (
            f"Paused by its urgency (normal) since {SINCE}: the threshold of this urgency for the free Claude"
            f" subscription quota of its organization is 6%; now net 4.3% free (measured {MEASURED}). It continues by"
            " itself once the figure is at 6% or above and the pause has lasted at least 15 minutes; raising the"
            " urgency lifts the pause at once when the figure reaches the new threshold, and always with urgent"
            f" ({command})."
        ),
    }


@pytest.mark.parametrize(
    ("variant", "named"),
    [
        ("general", "Claude subscription quota"),
        ("fable", "Claude subscription quota for Fable"),
        ("openai", "ChatGPT subscription quota"),
    ],
)
@pytest.mark.parametrize("figure", [None, {"free_percent": "4", "measured_at": MEASURED}, {"free_percent": 4}, 4.2])
def test_task_show_says_when_no_figure_is_measured(  # noqa: PLR0917 - the fixtures and the case
    tool: Tool, hub: HubFake, account: User, figure: object, variant: str, named: str
) -> None:
    """The hub sends the figure null without one; a malformed one counts as none (the tool computes nothing). The
    sentence names the quota the session draws on by its provider, for every one."""
    shown = _show(tool, hub, account, _hold(figure=figure, variant=variant, urgency="low", threshold=10.5))
    hold = shown["urgency_hold"]
    assert (hold["figure"], hold["variant"]) == (None, variant)
    quota = f"the threshold of this urgency for the free {named} of its organization is 10.5%;"
    assert quota in hold["text"]
    assert "below" not in hold["text"]  # a hold stands for its minimum time also at the threshold or above
    assert "no figure is measured now." in hold["text"]
    assert "Paused by its urgency (low)" in hold["text"]


def test_task_show_prints_nothing_without_a_hold(tool: Tool, hub: HubFake, account: User) -> None:
    """The switch off or an older hub: the field is absent; the hub's null for a task that is not held."""
    assert "urgency_hold" not in _show(tool, hub, account, absent=True)
    assert "urgency_hold" not in _show(tool, hub, account, None)


@pytest.mark.parametrize(
    "hold",
    [
        "held",
        _hold(session_id=None),
        _hold(urgency="urgent"),
        _hold(urgency=None),
        _hold(threshold="6"),
        _hold(threshold=True),
        _hold(variant="sonnet"),
        _hold(held_since=None),
    ],
)
def test_task_show_leaves_a_malformed_hold_out(tool: Tool, hub: HubFake, account: User, hold: object) -> None:
    assert "urgency_hold" not in _show(tool, hub, account, hold)


def test_task_show_shows_the_holds_of_the_contract(tool: Tool, hub: HubFake, account: User) -> None:
    """The answers of the shared contract fixtures (`task-get.response`): a hold with a figure, one without."""
    held = _show(tool, hub, account, _fixture("task-get.response", "urgency-hold")["urgency_hold"])
    assert held["urgency_hold"]["text"].endswith(
        "now net 4.3% free (measured 2026-11-21T11:58:30.000Z). It continues by itself once the figure is at 6% or"
        " above and the pause has lasted at least 15 minutes; raising the urgency lifts the pause at once when the"
        " figure reaches the new threshold, and always with urgent"
        f" (agent-platform task edit --task {held['task_id']} --urgency urgent)."
    )
    bare = _fixture("task-get.response", "urgency-hold-no-figure")["urgency_hold"]
    shown = _show(tool, hub, account, bare)["urgency_hold"]
    assert (shown["urgency"], shown["threshold"], shown["variant"], shown["figure"]) == ("low", 10, "fable", None)
    second = _fixture("task-get.response", "urgency-hold-second-program")["urgency_hold"]
    shown = _show(tool, hub, account, second)["urgency_hold"]
    assert (shown["urgency"], shown["threshold"], shown["variant"]) == ("high", 3, "openai")
    assert _fixture("task-get.response", "urgency-hold-null")["urgency_hold"] is None


def _fixture(kind: str, name: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((CONTRACTS / kind / "valid" / f"{name}.json").read_text())
    return found


def _holds(**changed: Any) -> dict[str, Any]:
    """`urgency_holds` of the shared contract fixture, with a third organization held once."""
    found = _fixture("subscriptions-summary.response", "urgency-holds")["urgency_holds"]
    return {**found, "orgs": [*found["orgs"], {"org_id": ORG_B, "held": 1, "general": None, "fable": 0}], **changed}


def _summary(hub: HubFake, account: User, tool: Tool, holds: object = None, *, absent: bool = False) -> Any:
    seed(hub, account)
    state_of(hub).announce = True
    # the shared fixture names the holds of a hub with the switch on; absent, the answer of a hub without them
    answer = {key: value for key, value in ANSWER.items() if key != "urgency_holds"}
    state_of(hub).summary = answer if absent else {**answer, "urgency_holds": holds}
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    return found


def test_the_summary_names_the_holds_per_organization(tool: Tool, hub: HubFake, account: User) -> None:
    found = _summary(hub, account, tool, _holds())
    below = "pauses low below 10%, normal below 6%, high below 3%, urgent never"
    assert found["urgency_holds"] == {
        "thresholds": {"low": 10, "normal": 6, "high": 3},
        "orgs": [
            {
                "org_id": ORG_A,
                "held": 2,
                "general": 5.5,
                "fable": 12,
                "line": f"Paused by urgency in organization {ORG_A}: 2 tasks held now"
                f" in the workgroups you read ({below}); net free: Claude 5.5%,"
                " Claude for Fable 12%",
            },
            {
                "org_id": ORG_Z,
                "held": 1,
                "general": None,
                "fable": None,
                "line": f"Paused by urgency in organization {ORG_Z}: 1 task held now"
                f" in the workgroups you read ({below}); net free: Claude no figure,"
                " Claude for Fable no figure",
            },
            {
                "org_id": ORG_B,
                "held": 1,
                "general": None,
                "fable": 0,
                "line": f"Paused by urgency in organization {ORG_B}: 1 task held now"
                f" in the workgroups you read ({below}); net free: Claude no figure,"
                " Claude for Fable 0%",
            },
        ],
    }
    # the lines of the summary stay as they were: the categories' and "Action needed" of the shared fixture
    assert [line.split(":")[0] for line in found["lines"]] == ["DFX Workspace", "View only", "Action needed"]


def test_the_summary_names_the_figure_of_the_second_agent_program(tool: Tool, hub: HubFake, account: User) -> None:
    """A hub that keeps the figure of the second agent program names it per organization, null without one; an older
    hub names none, and the line then says nothing of it (`test_the_summary_names_the_holds_per_organization`)."""
    holds = _fixture("subscriptions-summary.response", "urgency-holds-second-program")["urgency_holds"]
    first, other = _summary(hub, account, tool, holds)["urgency_holds"]["orgs"]
    assert (first["general"], first["fable"], first["openai"]) == (48, 12, 2.5)
    assert first["line"].endswith("net free: Claude 48%, Claude for Fable 12%, ChatGPT 2.5%")
    assert other["openai"] is None
    assert other["line"].endswith("net free: Claude 5.5%, Claude for Fable 5.5%, ChatGPT no figure")


def test_the_summary_prints_nothing_without_the_holds(tool: Tool, hub: HubFake, account: User) -> None:
    assert "urgency_holds" not in _summary(hub, account, tool, absent=True)
    assert "urgency_holds" not in _summary(hub, account, tool, None)


@pytest.mark.parametrize(
    "holds",
    [
        "holds",
        _holds(thresholds=None),
        _holds(thresholds={"low": 10, "normal": 6}),
        _holds(thresholds={"low": 10, "normal": "6", "high": 3}),
        _holds(orgs=None),
    ],
)
def test_the_summary_leaves_malformed_holds_out(tool: Tool, hub: HubFake, account: User, holds: object) -> None:
    assert "urgency_holds" not in _summary(hub, account, tool, holds)


def test_the_summary_leaves_a_malformed_organization_out(tool: Tool, hub: HubFake, account: User) -> None:
    good = _holds()["orgs"][0]
    # an organization that holds no task is none either (the hub names only those that hold one)
    orgs = ["org", {**good, "org_id": None}, {**good, "held": True}, {**good, "held": "2"}, {**good, "held": 0}, good]
    found = _summary(hub, account, tool, _holds(orgs=orgs))
    assert [org["org_id"] for org in found["urgency_holds"]["orgs"]] == [ORG_A]
    # a figure that is no number counts as none (a flag, a text, an object)
    odd = {**good, "general": True, "fable": {"free_percent": 12}}
    [shown] = _summary(hub, account, tool, _holds(orgs=[odd]))["urgency_holds"]["orgs"]
    assert (shown["general"], shown["fable"]) == (None, None)


def test_the_window_says_the_situation_in_words() -> None:
    task = uuid7()
    answer = {
        "task": {"task_id": task, "state": "working"},
        "attention": {"task_id": task, "category": "blocked", "reason": "urgency_hold"},
    }
    assert window.situation(answer) == (
        "The session is paused by its task's urgency while its organization's free subscription quota is low; it"
        " goes on by itself once the quota is at the threshold of its urgency or above and the pause has lasted at"
        " least 15 minutes; a higher urgency lifts the pause at once when the quota reaches its threshold, and urgent"
        f" always does (agent-platform task edit --task {task} --urgency urgent)."
    )


def test_the_figure_directly() -> None:
    assert urgencyhold.figure({"free_percent": 0, "measured_at": MEASURED}) == {
        "free_percent": 0,
        "measured_at": MEASURED,
    }
    assert urgencyhold.figure({"free_percent": False, "measured_at": MEASURED}) is None
    assert urgencyhold.figure({"free_percent": 1.5, "measured_at": 5}) is None
