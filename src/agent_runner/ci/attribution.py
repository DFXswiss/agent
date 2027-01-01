"""Which task the checks of a pull request belong to: pull request -> task -> workgroup (decisions D-12 and D-13,
spec 16 section 18.1 step 1).

`attribute(repo, number, config, pulls, pull_id)` answers an `Attribution` (the task, its workgroup and organization,
and the session that bears the checks' runtime) or a `Refusal` with a closed reason; nothing runs for a refused pull
request.

- Apart from the release rule below, a pull request counts only when a session of agent.dfx.swiss created it
  (`github.create_pull_request`, origin `device`): a pull request a person opened on GitHub, merely linked to a task,
  or only found already open by a session's request (`existing`), is not checked (`pull_request_not_from_agent`). Its
  runtime is borne by the session that created it (the hub books it to that session's task and workgroup).
- **Release rule** (extension of D-12, owner's order of 2026-12-06; spec 16 section 18.2): a pull request a release
  rule of the repository names (`repos.Repository.release`: the repository's own head branch - GitHub's repository IDs
  of head and base equal, no fork - and exactly that head and base branch) is served whoever opened it, attributed to
  the repository's fixed task and its session (`release_attribution`, basis `repository_task`, rule `release`), and its
  checks are not held for a Review 1 comment (its commits were each reviewed in their own pull request). A fork or
  another pair of branches follows the rules above.
- A repository without an entry in the configuration is `repository_not_served`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from agent_runner.ci.area import Owner
from agent_runner.ci.repos import CiConfig, Repository

BASIS = "pull_request"
RELEASE_BASIS = "repository_task"
RELEASE_RULE = "release_rule"
"""The `reason` of the audit rows and the word of the log lines of a head served by a release rule."""
REASONS = ("repository_not_served", "pull_request_not_from_agent")


@dataclass(frozen=True)
class Attribution:
    owner: Owner
    number: int
    basis: str = BASIS

    @property
    def release(self) -> bool:
        """Served by a release rule (module docstring): attributed to the fixed task, never held for Review 1."""
        return self.basis == RELEASE_BASIS


@dataclass(frozen=True)
class Refusal:
    reason: str


class Pulls(Protocol):
    async def find(self, repo: str, number: int, pull_id: int | None = None) -> Owner | None:
        """The owner of a pull request a session of this platform created, None otherwise; `pull_id`: GitHub's ID of
        the pull request where it is known, so a creation that names another ID does not count (`area.Area.pull`)."""


async def attribute(
    repo: str, number: int, config: CiConfig, pulls: Pulls, pull_id: int | None = None
) -> Attribution | Refusal:
    """The task of pull request `number` of `repo` (module docstring); `pull_id`: GitHub's ID of the pull request,
    None where the controller read none."""
    repository = config.repository(repo)
    if repository is None:
        return Refusal("repository_not_served")
    found = await pulls.find(repository.repo, number, pull_id)
    if found is None:
        return Refusal("pull_request_not_from_agent")
    return Attribution(found, number)


def release_attribution(
    repository: Repository, number: int, head_ref: str | None, base_ref: str, same_repository: bool
) -> Attribution | None:
    """The fixed task of `repository` for a pull request one of its release rules names, else None (module
    docstring)."""
    if not repository.release(head_ref, base_ref, same_repository):
        return None
    owner = Owner(repository.org_id, repository.wg_id, repository.task_id, repository.session_id)
    return Attribution(owner, number, RELEASE_BASIS)
