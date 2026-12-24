"""`pull_repos` of a main session's entry in the device state (`agent_hub.sessions.device_state`): the repositories in
which the session's task has an open pull request the hub knows, so the guest of a new VM knows them from the start.

The guest tells a main session to open its draft pull request on the first change of a repository for which it knows
no pull request of the task, and journals `session.pr_missing` (`agent_guest.draftpr`). It learned such pull requests
only from a `github.create_pull_request` of the task on the same VM, so a task that moved to a new VM was told again and
again (task 01a2a250 on 2026-12-23: seven moves, four `session.pr_missing`, four `duplicate` answers of the
`github.create_pull_request` the session sent to teach the guest). The hub knows the pull requests of the core
repositories in the clear (`hub.core_pull`, ADR-1137); the opaque links of every other repository (`hub.pr_link`) name
no repository, so they cannot be named here.

The repositories are the lower-case `owner/name` (`hub.core_repo.full_name`) of the open pull requests whose responsible
task is the session's task (`hub.core_pull.responsible_task`, the hub's one rule of ADR-1137 section 6,
`agent_hub.pulls.tasks`): the task that created it while it is open, else the newest open task that works on it, else
its title's task. A pull request of another task is not the task's, also when the task read, reviewed or commented on
it. A merged or closed pull request names nothing: a further change after the merge belongs in a new pull request, so
the guest rightly tells the session to open it (the hub's "no PR" mark still counts a merged link,
`agent_hub.sessions.rows`).

Only the main sessions the runner starts or resumes with the answer carry the field (`starting`): the runner hands it to
the guest's start alone, so a session at rest needs none until it is started again. They are the sessions still to
start (`requested`, `vm_assigning`, `vm_ready`), a session `resuming`, and a session with a prompt in the answer's
`pending_prompts` - the runner resumes a `suspended` session for its next prompt, with the device state that names the
prompt. A resume without a prompt (the continuation after a rate limit, the conflict watch) gets no field and keeps
what its own VM learned, as before. That bounds the read to a handful of tasks per device whatever it holds at rest
(ADR-1191: a device with 20,000 resting main sessions of tasks with open pull requests took a median of 62 ms and at
most 94 ms for the read of every task).

One statement for those tasks: the partial index `core_pull_open_responsible` (`responsible_task, repo_id` of the open
pull requests, migration `20261222190503_core_pull_responsible_task`) and the primary key of `hub.core_repo`; at most
`MAX_REPOS` per task, the bound of the contract.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]
MAX_REPOS = 100
"""The most repositories of one entry (`contracts/api/device-state.response.json`, `pull_repos`)."""
OPEN_PULL_REPOS = (
    "SELECT DISTINCT p.responsible_task::text, r.full_name FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.responsible_task = ANY(%s::uuid[]) AND p.state = 'open' AND r.full_name IS NOT NULL"
)
"""The task and repository of each open pull request whose responsible task is one of the tasks (module docstring)."""
TO_START = frozenset({"requested", "vm_assigning", "vm_ready", "resuming"})
"""The states of a main session the runner starts or resumes without a prompt of the answer (module docstring)."""


def starting(state: str, *, prompted: bool) -> bool:
    """Whether a main session in `state` gets `pull_repos`: one still to start or resuming, or one the answer hands a
    prompt (`prompted`), which the runner resumes for it when it rests (module docstring)."""
    return state in TO_START or prompted


def of_tasks(connection: Connection, tasks: Sequence[str]) -> dict[str, list[str]]:
    """Per task with at least one, its repositories with an open pull request it is responsible for, sorted (module
    docstring); no statement without tasks."""
    if not tasks:
        return {}
    found: dict[str, set[str]] = {}
    for task, repo in connection.execute(OPEN_PULL_REPOS, (list(tasks),)).fetchall():
        found.setdefault(str(task), set()).add(str(repo))
    return {task: sorted(repos)[:MAX_REPOS] for task, repos in found.items()}
