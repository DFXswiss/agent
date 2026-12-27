"""The lines the runner adds to the harness context of a guest with the change HARNESS-CORE and of an older one
(ADR-2944; `agent_runner.subagents.guest_features.HARNESS_CORE`): a guest whose rules are the small core gets short
lines, an older guest the former ones, whose words its rules refer to."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.modes import session_request as modes
from agent_runner.modes import state
from agent_runner.profiles import model
from agent_runner.profiles import session_request as profiles
from agent_runner.sessions import harness
from agent_runner.subagents import controller, guest_features

WIDTH = 120
CONTEXT = "- Task: x\n"
FACTS: dict[str, Any] = {
    "org": ("o", "O"),
    "workgroup": ("w", "W", True),
    "task": ("t", "T"),
    "owner": "B",
    "rights": "write",
    "limits": (5, 0, 0, 0, 20, 100),
}


def test_only_a_guest_that_names_the_change_has_it() -> None:
    assert guest_features.HARNESS_CORE.name in guest_features.KNOWN_CHANGES
    assert guest_features.supports(("0.90.0", ["HARNESS-CORE"]), guest_features.HARNESS_CORE)
    assert not guest_features.supports(("0.90.0", ["OUTSIDE-HUB-RULES"]), guest_features.HARNESS_CORE)
    assert not guest_features.supports(None, guest_features.HARNESS_CORE)


@pytest.mark.parametrize("github", [None, "octo-user"])
def test_the_facts_are_short_only_for_a_guest_with_the_change(github: str | None) -> None:
    former = harness.context_markdown(**FACTS, github=github)
    short = harness.context_markdown(**FACTS, github=github, short=True)
    assert former.splitlines()[:5] == short.splitlines()[:5]
    assert "- Subagent limits (settings of the platform): depth 5" in former
    assert "; a subagent waits for a device only below 20 live sessions of its task and 100 waiting subagents" in former
    assert "- Subagent limits: depth 5" in short
    assert max(map(len, short.splitlines())) <= WIDTH
    connected = harness.GITHUB_NOT_CONNECTED if github is None else harness.GITHUB_CONNECTED.format(login=github)
    assert former.splitlines()[-1] == connected


@pytest.mark.parametrize("core", [True, False])
def test_a_subagent_learns_its_parent_from_the_core_and_the_guest(monkeypatch: pytest.MonkeyPatch, core: bool) -> None:
    """The guest's own block names the parent session and the core says how a subagent works, so with the change the
    runner adds no line (`amend` and `resume_request` both add it through `_add_line`)."""

    async def current_guest(_db: Any, vm: str | None, feature: Any) -> bool:
        assert (vm, feature.name) == ("vm-00000001", "HARNESS-CORE")
        return core

    monkeypatch.setattr(controller, "current_guest", current_guest)
    subagents: Any = object.__new__(controller.Subagents)
    subagents.env = SimpleNamespace(db=None, desired=None)
    session: Any = SimpleNamespace(parent_id="p", task_id="t", vm_id="vm-00000001")
    request: dict[str, Any] = {"harness": {"context_markdown": CONTEXT}}
    asyncio.run(subagents.resume_request(session, request))
    added = request["harness"]["context_markdown"].removeprefix(CONTEXT)
    assert (added == "") is core
    assert added.startswith("- You are a subagent session of session `p` for task `t`;") is not core


@pytest.mark.parametrize("core", [True, False])
@pytest.mark.parametrize("depth", [0, 1])
def test_the_modes_bind_the_main_session(monkeypatch: pytest.MonkeyPatch, core: bool, depth: int) -> None:
    """With the change a subagent reads nothing of the modes; an older guest's subagent keeps the former line."""

    async def current_guest(_conn: Any, _vm: str | None, _feature: Any) -> bool:
        return core

    async def active(_conn: Any, _task: str) -> list[str]:
        return ["auto_merge", "coordinator"]

    class Pool:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_found: object) -> None:
            return None

    monkeypatch.setattr(modes, "current_guest", current_guest)
    monkeypatch.setattr(state, "active", active)
    monkeypatch.setattr(modes, "store_session", lambda _pool: Pool())
    session: Any = SimpleNamespace(task_id="t", vm_id="vm-00000001", depth=depth)
    request: dict[str, Any] = {"harness": {"context_markdown": CONTEXT}}
    asyncio.run(modes.amend(SimpleNamespace(pool=None), session, request))
    added = request["harness"]["context_markdown"].removeprefix(CONTEXT)
    if core:
        assert added == ("" if depth else "- Working modes of this task: auto_merge, coordinator.")
    else:
        assert 'Follow the sections "Working mode: auto_merge", "Working mode: coordinator"' in added


def test_the_short_line_of_a_profile_names_it_and_its_reach() -> None:
    profile = model.Profile("development", frozenset({"browser.input", "github.commit"}), "task")
    assert profiles.harness_line(profile, 0, short=True) == "- Rights profile: development; reads: task."
