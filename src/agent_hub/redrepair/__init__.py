"""The hub orders the repair of a red branch and follows it until the branch is green (ADR-4983).

- `store`: the one repair of each cause (`hub.core_branch_repair`) and its rule (`step`); `read`: what a page shows.
- `reruns`: the one re-run of the failed light checks before a cause `infrastructure` gets a repair.
- `orders`: who gets an attempt - the task of the causing pull request or a new one -, and when an attempt failed.
- `settings`, `routes`: who owns the tasks the hub creates for a repository, `PUT /v1/orgs/{org}/repair-owner`.
- `jobs`: `redrepair.sweep`, woken by `announce` after each change of a cause.

The notices to the sessions are `agent_hub.notices.repair`; the causes come from `agent_hub.pulls.redbranch`.
"""

from __future__ import annotations

import threading

from agent_hub.jobs.runner import wake

JOB = "redrepair.sweep"
_ANNOUNCED = threading.Event()


def announce() -> None:
    """The judge of the branches changed a cause and committed it: the job runs now."""
    _ANNOUNCED.set()
    wake(JOB)


def taken() -> bool:
    """Whether a change was announced since the last call."""
    found = _ANNOUNCED.is_set()
    _ANNOUNCED.clear()
    return found
