"""Which task the checks of a pull request belong to: pull request -> task -> workgroup (decisions D-12 and D-13,
spec 16 section 18.1 step 1).

`attribute(repo, number, config, pulls)` answers an `Attribution` (the task, its workgroup and organization, and the
session that bears the checks' runtime) or a `Refusal` with a closed reason; nothing runs for a refused pull request.

- A pull request counts only when a session of agent.dfx.swiss created it (`github.create_pull_request`, origin
  `device`): a pull request a person opened on GitHub, merely linked to a task, or only found already open by a
  session's request (`existing`), is not checked (`pull_request_not_from_agent`). Its runtime is borne by the session that created it (the hub books it to that
  session's task and workgroup).
- The release pull request `develop` -> `main` of the repository's fixed task (spec 16 section 18.2) is opened by that
  task's session, so it is attributed the same way.
- A repository without an entry in the configuration is `repository_not_served`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from agent_runner.ci.area import Owner
from agent_runner.ci.repos import CiConfig

BASIS = "pull_request"
REASONS = ("repository_not_served", "pull_request_not_from_agent")


@dataclass(frozen=True)
class Attribution:
    owner: Owner
    number: int
    basis: str = BASIS


@dataclass(frozen=True)
class Refusal:
    reason: str


class Pulls(Protocol):
    async def find(self, repo: str, number: int) -> Owner | None:
        """The owner of a pull request a session of this platform created, None otherwise."""


async def attribute(repo: str, number: int, config: CiConfig, pulls: Pulls) -> Attribution | Refusal:
    """The task of pull request `number` of `repo` (module docstring)."""
    repository = config.repository(repo)
    if repository is None:
        return Refusal("repository_not_served")
    found = await pulls.find(repository.repo, number)
    if found is None:
        return Refusal("pull_request_not_from_agent")
    return Attribution(found, number)
