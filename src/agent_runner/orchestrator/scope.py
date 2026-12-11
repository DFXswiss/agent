"""What the relay forwards for a session with the rights profile `orchestrator` (ADR-320 section 3; the owner's decision
of 2026-12-01: the orchestrator captures tasks and manages other sessions, nothing else).

The runner's copy of the hub's rule (`agent_hub.agents.scope.ORCHESTRATION_WRITES`; a test holds both equal): every
`GET` (reading a task's state and messages needs its user's logs, keys and rows), the agent's own routes
(`/v1/agent/...`) and exactly these writes: create a task, prompt a task, withdraw a waiting prompt, close a task, stop
or interrupt a session, switch a working mode of a task on or off (the hub then judges it as for every session agent,
ADR-098 section 3), and - since ADR-908 - upload and commit a prompt's attachment (a Telegram picture or file, or one
passed on with `--attach`), pause or resume a monitor (ADR-940 section 7; the relay forwards the route, and the hub
admits only `paused` from the orchestrator's agent, `403 forbidden` `paused_only` for the interval or a bound). Any
other relayed request of such a session is refused before it reaches the hub.
"""

from __future__ import annotations

import re

ORCHESTRATOR = "orchestrator"
_ID = r"[0-9a-f-]{36}"
_MODE = r"[a-z][a-z0-9_]{0,31}"
"""A mode name (`agent_hub.modes.routes.mode_name`)."""
_INDEX = r"(?:0|[1-9][0-9]?)"
"""A chunk index (`agent_hub.attachments.routes.INDEX_RE`; the hub checks it against `MAX_CHUNKS`)."""
ORCHESTRATION_WRITES: dict[tuple[str, str], re.Pattern[str]] = {
    ("POST", "/v1/tasks"): re.compile(r"/v1/tasks"),
    ("POST", "/v1/tasks/{task}/prompts"): re.compile(rf"/v1/tasks/{_ID}/prompts"),
    ("POST", "/v1/tasks/{task}/prompts/{event}/withdraw"): re.compile(rf"/v1/tasks/{_ID}/prompts/{_ID}/withdraw"),
    ("POST", "/v1/tasks/{task}/close"): re.compile(rf"/v1/tasks/{_ID}/close"),
    ("POST", "/v1/sessions/{session}/control"): re.compile(rf"/v1/sessions/{_ID}/control"),
    ("PUT", "/v1/tasks/{task}/modes/{mode}"): re.compile(rf"/v1/tasks/{_ID}/modes/{_MODE}"),
    ("DELETE", "/v1/tasks/{task}/modes/{mode}"): re.compile(rf"/v1/tasks/{_ID}/modes/{_MODE}"),
    ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"): re.compile(
        rf"/v1/workgroups/{_ID}/attachments/{_ID}/chunks/{_INDEX}"
    ),
    ("POST", "/v1/workgroups/{wg}/attachments/{object}/commit"): re.compile(
        rf"/v1/workgroups/{_ID}/attachments/{_ID}/commit"
    ),
    ("PUT", "/v1/tasks/{task}/monitor"): re.compile(rf"/v1/tasks/{_ID}/monitor"),
}
AGENT_ROUTES = re.compile(r"/v1/agent/[A-Za-z0-9/_-]*")


def relay_allowed(profile_name: str | None, method: str, target: str) -> bool:
    """Whether the relay forwards `method target` of a session whose effective profile is `profile_name`."""
    if profile_name != ORCHESTRATOR or method == "GET":
        return True
    path = target.split("?", 1)[0]
    if AGENT_ROUTES.fullmatch(path):
        return True
    return any(
        method == want and pattern.fullmatch(path) for (want, _template), pattern in ORCHESTRATION_WRITES.items()
    )
