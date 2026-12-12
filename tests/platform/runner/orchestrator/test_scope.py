"""U-RUN-orchestrator (ADR-320 section 3, the owner's decision of 2026-12-01): the relay forwards for a session with the
rights profile `orchestrator` only reads, the agent's own routes and the orchestration writes - capture a task, prompt
it, withdraw a waiting prompt, close it, stop or interrupt a session, switch its working modes (E-49), pause or resume
a monitor (ADR-940 section 7); every other write is refused before the hub."""

from __future__ import annotations

import pytest

from agent_runner.orchestrator.scope import relay_allowed

TASK = "01a22cd6-b129-723e-b1b6-1149bfc846bc"
EVENT = "01a22cdd-9c7d-774b-b550-7da7c7bb9bee"


@pytest.mark.parametrize(
    ("method", "target"),
    [
        ("POST", "/v1/tasks"),
        ("POST", f"/v1/tasks/{TASK}/prompts"),
        ("POST", f"/v1/tasks/{TASK}/prompts/{EVENT}/withdraw"),
        ("POST", f"/v1/tasks/{TASK}/close"),
        ("POST", f"/v1/sessions/{EVENT}/control"),
        ("PUT", f"/v1/tasks/{TASK}/modes/a38"),
        ("DELETE", f"/v1/tasks/{TASK}/modes/merge_lane"),
        ("PUT", f"/v1/tasks/{TASK}/monitor"),  # pause and resume a monitor (ADR-940 section 7)
        ("GET", f"/v1/tasks/{TASK}/monitor"),
        ("GET", "/v1/monitors"),
        ("GET", "/v1/modes"),
        ("GET", f"/v1/tasks/{TASK}?after=3"),
        ("GET", "/v1/orgs/x/log"),
        ("POST", "/v1/agent/identity"),
        ("GET", "/v1/agent/me"),
    ],
)
def test_the_orchestration_routes_are_forwarded(method: str, target: str) -> None:
    assert relay_allowed("orchestrator", method, target)


@pytest.mark.parametrize(
    ("method", "target"),
    [
        ("POST", "/v1/orgs/x/log"),  # members, workgroups, devices
        ("POST", "/v1/events"),  # whiteboards
        ("PUT", "/v1/me/credentials/github"),
        ("POST", "/v1/device-requests"),  # GitHub and mail through the device
        ("PUT", f"/v1/tasks/{TASK}/agent-profile"),
        ("PUT", f"/v1/tasks/{TASK}/fields"),
        ("DELETE", "/v1/me/agents"),
        ("POST", "/v1/community/messages"),
        ("POST", "/v1/tasks/x/prompts"),  # not an ID
        ("POST", f"/v1/tasks/{TASK}/prompts/extra"),
        ("PUT", f"/v1/tasks/{TASK}/modes/Bad"),  # not a mode name
        ("PUT", f"/v1/tasks/{TASK}/modes/a38/driver"),
        ("POST", f"/v1/tasks/{TASK}/modes/a38"),
        ("PUT", "/v1/tasks/x/monitor"),  # not an ID
        ("PUT", f"/v1/tasks/{TASK}/monitor/runs/{EVENT}"),  # the device's own report
        ("DELETE", f"/v1/tasks/{TASK}/monitor"),
    ],
)
def test_every_other_write_of_the_orchestrator_is_refused(method: str, target: str) -> None:
    assert not relay_allowed("orchestrator", method, target)
    # any other profile, and no profile, as before
    assert relay_allowed(None, method, target)
    assert relay_allowed("development", method, target)
