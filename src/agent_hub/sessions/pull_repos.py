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

Every main session whose task has one carries the field, whatever its state: the runner builds every start and resume
from the device state it holds - a resume for a prompt, and the platform's own resumes of a `suspended` session (a
working mode's job and a ping, `prompts.wake.wake_vm`; the auto-fix, the obligations, the conflict watch, the
continuations after a rate limit or a credit stop, a Telegram wake) - so the entry must name it at rest as well.

The statement is driven from the open pull requests, not from the sessions (ADR-1191): it reads the open pull requests
with a responsible task in the coordinated core repositories of the listed sessions' organizations (the core
repositories of an organization, then their open pull requests by the partial indexes of `state = 'open'`), and
each listed session's task is looked up among them. Only a session of the core organization links a pull request
(`agent_hub.pulls.tasks.check_pull`), and a title names a task of the pull request's organization, so a pull
request's responsible task is always a task of its repository's organization and no pull request of a listed task is
left out. Its cost follows the open pull requests of those organizations - hundreds - not the listed sessions: reading
per task cost a median of 62 ms and at most 94 ms for a device with 20,000 resting main sessions. At most `MAX_REPOS`
per task, the bound of the contract.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import psycopg

from agent_hub.db import kept

Connection = psycopg.Connection[Any]
MAX_REPOS = 100
"""The most repositories of one entry (`contracts/api/device-state.response.json`, `pull_repos`)."""
OPEN_PULL_REPOS = (
    "SELECT p.responsible_task::text, r.full_name FROM hub.core_repo r"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " WHERE r.org_id = ANY(%s::uuid[]) AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND p.responsible_task IS NOT NULL"
)
"""The responsible task and repository of each open pull request with one in the listed, coordinated core repositories
of the organizations (module docstring). A repository removed from the core list keeps its open rows, which nothing
reads any more, and one the hub reads only for the overview (`coordinated` false) takes no part in coordination and its
task links (ADR-1516 section 2): neither names anything, like the other reads of a task's open pull requests
(`agent_hub.openpulls.store`, `agent_hub.prflow.store`)."""


def of_tasks_read(orgs: Collection[str]) -> kept.Read:
    """The read of `of_tasks`."""
    return kept.Read(OPEN_PULL_REPOS, (sorted(orgs),))


def of_tasks(connection: Connection, orgs: Collection[str]) -> dict[str, list[str]]:
    """Per task of `orgs` with at least one, listed or not, its repositories with an open pull request it is responsible
    for, sorted (module docstring): one statement over the open pull requests of `orgs`, none without an organization.
    The caller looks its sessions' tasks up in the answer: a set of the listed tasks to filter by cost more time than
    the statement (20,000 sessions, #3049)."""
    if not orgs:
        return {}
    found: dict[str, list[str]] = {}
    for task, repo in kept.rows(connection, of_tasks_read(orgs)):
        repos = found.get(task)
        if repos is None:
            found[task] = [repo]
        elif repo not in repos:
            repos.append(repo)
    for repos in found.values():
        if len(repos) > 1:  # most tasks have one
            repos.sort()
            del repos[MAX_REPOS:]
    return found
