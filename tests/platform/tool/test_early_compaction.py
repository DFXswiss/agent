"""The choice of the earlier compaction in the agent tool (ADR-5798): `--no-early-compaction` of `task create` and
`task capture` sends `early_compaction: false`, without it nothing is sent, and `task show` names what the hub
answers."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg


def _sent(hub: HubFake) -> dict[str, Any]:
    bodies = [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("POST", "/v1/tasks")]
    return dict(bodies[-1])


@pytest.mark.parametrize("command", [("create", "--text", "Build it"), ("capture", "--title", "Look at it")])
def test_the_option_sends_the_choice_and_its_absence_sends_nothing(
    tool: Tool, hub: HubFake, account: User, command: tuple[str, ...]
) -> None:
    wg = default_wg(hub, account)
    name, *rest = command
    code, made = tool.run("task", name, "--wg", wg, *rest)
    assert code == 0, made
    assert "early_compaction" not in _sent(hub)
    assert "early_compaction" not in made
    code, made = tool.run("task", name, "--wg", wg, *rest, "--no-early-compaction")
    assert code == 0, made
    assert (_sent(hub)["early_compaction"], made["early_compaction"]) == (False, False)


def test_task_show_names_the_hubs_answer(tool: Tool, hub: HubFake, account: User) -> None:
    made = tool.run("task", "create", "--wg", default_wg(hub, account), "--text", "Build it")[1]
    row = hub.tasks[made["task_id"]]["task"]
    row.pop("compaction", None)
    assert "compaction" not in tool.run("task", "show", "--task", made["task_id"])[1]["task"]
    row["compaction"] = {"chosen": False, "early": False, "tokens": None, "reason": "choice"}
    assert tool.run("task", "show", "--task", made["task_id"])[1]["task"]["compaction"] == row["compaction"]
