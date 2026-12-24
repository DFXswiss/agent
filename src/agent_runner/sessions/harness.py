"""Harness context and resource limits of a session start (05-runner.md sections 4.3, 8 and 13; 03-api.md section 7.1).

The guest renders the harness file from its static rules and the `harness.context_markdown` of `POST /v1/sessions`:
the confidential part only the runner knows (org, workgroup and task names and IDs, task owner display name, the
owner's rights in the workgroup, the subagent limits of the platform's settings - `unknown` while the hub sends none,
ADR-088 section 2, and after them, apart, the bounds on a subagent that waits for a device when the hub sends them,
E-92-V5). `context_markdown` produces exactly the block that
`agent_guest.harness.context_markdown` documents (the guest package runs in the VM, so the format is copied here; a
test keeps both equal). Names come from the decrypted profile events (`profiles.names`); a name the device has not
received yet is shown as `unknown` - the start never waits for it.

Rights: the owner's access to the workgroup in the verified membership log (`write`, `read`); an owner without
access has `none`.

GitHub (KOR-25, 05-runner.md section 12 step 3): `github_login(context, owner_id)` is the login of the owner's `github`
credential when it is cached on this device and opens (no hub or GitHub request, so the start never waits); anything
else is "not connected", with the rule to request GitHub operations anyway (the runner holds them and asks the owner).
The line travels in the context block, so it reaches guests of older golden versions too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from agent_runner.credentials import cache
from agent_runner.crypto.log.state import OrgState
from agent_runner.orgs.db import session
from agent_runner.sessions.profiles import Names
from agent_runner.subagents.limits import waiting_phrase

UNKNOWN = "unknown"
SubagentValues = tuple[int | None, ...]
"""Subagent depth, running children per task, children per task, runtime of a child in seconds: the settings of the
platform (`subagents.limits.values`, ADR-088 section 2; 0 = no limit, None = unknown: an older hub); then optionally
the two bounds on a child that waits for a device, the live sessions of its task and the waiting subagents of its
parent's device (E-92-V5; None or left out: the hub sends none, and the line names none)."""
GIB = 1024**3
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")

GITHUB_CONNECTED = (
    "- GitHub of the task owner: connected as {login}; it acts only in the workgroups the owner released it to"
)
"""The owner's connection acts only where released and while the owner writes there (KONZEPT E-72 point 1B): the
line names the login of the cached record, not whether it may act in this session's workgroup (Review 2 at 4856950)."""
GITHUB_NOT_CONNECTED = (
    "- GitHub of the task owner: not connected. If the task needs GitHub, request the GitHub operation anyway; the"
    " platform asks the task owner to connect and then continues it. Do not explain what is missing and do not offer"
    " workarounds."
)


@dataclass(frozen=True)
class Limits:
    memory_max: int
    cpu_quota: int
    tasks_max: int
    runtime_max_sec: int

    def body(self) -> dict[str, int]:
        return {
            "memory_max": self.memory_max,
            "cpu_quota": self.cpu_quota,
            "tasks_max": self.tasks_max,
            "runtime_max_sec": self.runtime_max_sec,
        }


MAIN_LIMITS = Limits(memory_max=4 * GIB, cpu_quota=200, tasks_max=256, runtime_max_sec=8 * 3600)
"""05-runner.md section 4.3: `MemoryMax=4G`, `CPUQuota=200%`, `TasksMax=256`, `RuntimeMaxSec=8h` (main sessions)."""


def inline(value: str) -> str:
    """One line of text (copy of `agent_guest.harness.inline`)."""
    return " ".join(value.replace("`", "'").split())


def context_markdown(
    *,
    org: tuple[str, str],
    workgroup: tuple[str, str, bool],
    task: tuple[str, str],
    owner: str,
    rights: str,
    limits: SubagentValues,
    github: str | None = None,
) -> str:
    """The context block (copy of `agent_guest.harness.context_markdown`)."""
    wg_id, wg_name, is_default = workgroup
    default = " (default workgroup)" if is_default else ""
    return "\n".join(
        [
            f"- Organization: {inline(org[1])} (`{inline(org[0])}`)",
            f"- Workgroup: {inline(wg_name)}{default} (`{inline(wg_id)}`)",
            f"- Task: {inline(task[1])} (`{inline(task[0])}`)",
            f"- Task owner: {inline(owner)}",
            f"- Rights of the task owner in the workgroup: {inline(rights)}",
            f"- Subagent limits (settings of the platform): {subagent_limits(limits)}",
            GITHUB_NOT_CONNECTED if github is None else GITHUB_CONNECTED.format(login=inline(github)),
        ]
    )


def subagent_limits(limits: SubagentValues) -> str:
    """The subagent limits in words (copy of `agent_guest.harness.subagent_limits`)."""
    depth, running, total, runtime = limits[:4]
    if depth is None or running is None or total is None or runtime is None:
        return UNKNOWN
    words = ", ".join(
        [
            f"depth {depth}" if depth else "no depth limit",
            f"{running} running at a time" if running else "no limit of running subagents",
            f"{total} per task" if total else "no limit per task",
            f"runtime at most {runtime} s" if runtime else "no runtime limit",
        ]
    )
    # the bounds on a subagent that waits for a device, apart from the limits (E-92-V5), when the hub sends them
    task_live, device_waiting = (*limits[4:], None, None)[:2]
    waiting = waiting_phrase(task_live, device_waiting)
    return words if waiting is None else f"{words}; {waiting}"


async def github_login(context: Any, owner_id: str) -> str | None:
    """The login of the owner's cached `github` credential; None when none is cached or it does not open."""
    try:
        async with session(context.pool) as conn:
            if await cache.cached(conn, owner_id, "github") is None:
                return None
        async with cache.opened(context, owner_id, "github") as body:
            login = body.get("login")
    except Exception:
        return None
    return login if isinstance(login, str) and LOGIN_RE.fullmatch(login) else None


def rights(state: OrgState | None, owner_id: str, wg_id: str) -> str:
    """The owner's explicit access; an admin's inherited read does not reach a session (ADR-058 section 1)."""
    access = None if state is None else state.explicit_access(owner_id, wg_id)
    return access if access in ("read", "write") else "none"


def is_default(state: OrgState | None, wg_id: str) -> bool:
    return state is not None and state.default_wg == wg_id


def session_context(
    *,
    names: Names,
    state: OrgState | None,
    org_id: str,
    wg_id: str,
    task_id: str,
    owner_id: str,
    limits: SubagentValues,
    github: str | None = None,
) -> str:
    return context_markdown(
        org=(org_id, names.org or UNKNOWN),
        workgroup=(wg_id, names.workgroup or UNKNOWN, is_default(state, wg_id)),
        task=(task_id, names.task or UNKNOWN),
        owner=names.owner or UNKNOWN,
        rights=rights(state, owner_id, wg_id),
        limits=limits,
        github=github,
    )
