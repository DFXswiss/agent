"""The repositories of a main session's task with an open pull request the hub knows, with every start of the session
(contracts/changes/PULL-REPOS.md).

The guest tells a main session to open its draft pull request on the first change of a repository for which it knows
no pull request of the task (`agent_guest.draftpr`), and learned such a pull request only on its own VM: a task that
moved to a new VM was told again, journaled `session.pr_missing`, and its session sent `github.create_pull_request`
again to teach the guest (task 01a2a250 on 2026-12-23: seven moves, four of each). The hub names the repositories in
the session's entry of the device state (`pull_repos`, `agent_hub.sessions.pull_repos`, rule E-76: the hub decides,
the runner only hands it on), and `fields` puts them into the guest request of every start of a main session - a new
start, a start set up again, a failover successor and a restored start (`sessions.start`) and a resume on its own or
another VM (`prompts.resume`), like the limits of `sessions.lifetime`.

- Only for a main session (`depth` 0) whose entry names them, and only to a guest with the change `PULL-REPOS`
  (`PULLS`; no VM yet: a new VM is cloned from the current golden). An older guest's contract refuses the field, so it
  never gets it (logged as `pull_repos_unsupported`) and keeps what its own VM learned.
- A list out of the contract's form (`contracts/api/device-state.response.json`, `pull_repos`) is sent to no guest, so
  a defect of the hub never fails a start; the runner logs it (`pull_repos_unusable`).
- No entry, no list or an older hub: nothing is sent, as before. The hub names the list on every main session whose
  task has one, in every state (`agent_hub.sessions.pull_repos.of_tasks`), so the platform's resumes of a resting
  session without a prompt carry it too: `prompts.wake.wake_vm` (a working mode's job, a ping, the auto-fix, the
  obligations) and `Resumer.resume` of a notice or an order (the conflict watch, a continuation).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.sessions import lifetime
from agent_runner.subagents import guest_features

PULLS = guest_features.Change("PULL-REPOS")
"""The guest change that takes `pull_repos` with a session's start (`sessions-create.request.json`)."""
FIELD = "pull_repos"
MAX_REPOS = 100
"""The bound of the list in both contracts."""
_REPO_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}")


def listed(found: Mapping[str, Any] | None) -> list[str] | None:
    """The entry's `pull_repos` in the contract's form; None without one. `ValueError` for a list out of form."""
    value = None if found is None else found.get(FIELD)
    if value is None:
        return None
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_REPOS or len(set(map(str, value))) != len(value):
        raise ValueError("pull_repos is not a list of 1 to 100 distinct repositories")
    if not all(isinstance(repo, str) and _REPO_RE.fullmatch(repo) for repo in value):
        raise ValueError("pull_repos names a repository out of form")
    return [str(repo) for repo in value]


async def fields(env: Any, session_id: str, depth: int, vm_id: str | None) -> dict[str, Any]:
    """The field of the guest request of a main session's start (module docstring); empty when nothing is sent."""
    if depth != 0:
        return {}
    try:
        repos = listed(lifetime.entry(env.desired, session_id))
    except ValueError:
        env.line(f"pull_repos_unusable session_id={session_id}")
        return {}
    if repos is None:
        return {}
    if not await guest_features.current_guest(env.db, vm_id, PULLS):
        env.line(f"pull_repos_unsupported session_id={session_id} vm_id={vm_id}")
        return {}
    return {FIELD: repos}
