"""The light checks the coordinator has started on push (ADR-1478): the light workflow set of the CI gate of ADR-902 per
repository, the hub's copy of `$defs/light` of `contracts/workflow-dispatch.json` (the pairs a session's
`github.workflow_dispatch` names as light checks; a test keeps both equal). The hub sees the core repositories' pull
requests in the clear (ADR-1137), so the coordinator's job names the repository, the branch and these workflows.

`platform_runs(repo)`: whether the platform runs the light checks of a repository itself (`PLATFORM`), no workflow.
`workflows_of(repo)`: the light workflows of a repository (its name in any case), none for another one.
`takes_base(repo, workflow)`: whether a light workflow also takes the input `base`, as its repository's gate passes it.
`runs_of(repo)`: the names the runs of those workflows carry on GitHub (`RUNS`), none for another repository.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from agent_hub import repo_names
from agent_hub.dfx_app import identity

LIGHT: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "dfxswiss/agent": ("platform-pr-check.yml", "platform-static.yml"),
        "dfxswiss/app": ("pr.yml",),
    }
)
"""The light workflows per repository (lower case), each a file name below `.github/workflows`."""
RUNS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "dfxswiss/agent": ("platform-pr-check", "platform-static"),
        "dfxswiss/app": ("PR CI",),
    }
)
"""The workflow names of the runs of `LIGHT`, per repository: the `name:` of each workflow file, which GitHub gives its
runs and the hub's reader keeps in `hub.core_check.workflow` (`agent_hub.pulls.graphql`); the file name is not kept
there. DFXswiss/app's `pr.yml` is named `PR CI` (its develop at 27b1c2a0b), so the file name says nothing of the run.
Only a run of one of these is a run of the light checks (`agent_hub.prflow.store.read_pull`): a skipped
`cancel older runs / ... / nothing to run` of the canceller (ADR-957) lies on every head of DFXswiss/agent."""
WITH_BASE: frozenset[tuple[str, str]] = frozenset({("dfxswiss/app", "pr.yml")})
"""The light workflows that also take the input `base`, the pull request's base branch, as the gate of their repository
passes it (DFXswiss/app's `ci-after-review-1.yml`: without it `pr.yml` runs the whole Jest suite instead of the tests
the change touches); every light workflow takes `pr` and `head`."""


def manual_retry(repo: str) -> bool:
    """The automatic jobs of this repository already allocate its whole per-update budget (ADR-1467): no red run is
    retried but one its time limit or a failure of a runner ended. A start that brought no run used none of that
    budget, so its one recovery stays (`agent_hub.prflow.plan.NO_RUN`)."""
    return repo_names.named(("dfxswiss/agent",), repo)


PLATFORM: Mapping[str, tuple[str, ...]] = MappingProxyType({"dfxswiss/backend": ("checks", "format")})
"""The repositories whose light checks the platform runs itself (lower case) and the names of those checks as the hub
knows them (for DFXswiss/backend the statuses `agent/format`, `agent/checks` and their aggregate `agent/ci`). The names
are what the hub's own start shows in the Agent API (`agent_hub.cistart.jobs`): the hub keeps no content of a file, so
it does not know `.agent/ci.json` of the base, and the CI controller starts for such a start the light checks that
definition names (`agent_runner.ci.controller.ALL_LIGHT`), never a heavy one. Only a controller from before the device's
list `automatic` starts exactly these names (`agent_hub.cistart.store`), so a light check of the base that is renamed or
becomes heavy is changed here as well while such a controller may run. The CI controller holds until the clean Review 1
record of the head and then starts (`agent_runner.ci.controller`, `_review1` answers `BY_RECORD`). No
runner takes the GitHub Actions jobs of DFXswiss/backend any more, so the light workflows its trusted
`.github/pr-guard.json` names would only queue: the hub dispatches, recovers and re-runs no GitHub workflow of such a
repository (`agent_hub.prflow.plan`, `agent_hub.prflow.dispatch`). A control check such a file requires is judged by
the hub itself (`agent_hub.automerge.rules.database_notice`, ADR-3826), and a head merges only with `STATUS` passed on
it (`agent_hub.automerge.hubfacts`, "Light checks the platform runs"). DFXswiss/agent's `.agent/ci.json` names a light
check as well, but its light workflows run on GitHub's runners, so it is not listed."""


STATUS = "agent/ci"
"""The status over the light checks of a head the CI controller posts once it took the head
(`agent_runner.ci.aggregate.CONTEXT`). It passes only when every light check of the head passed and at least one ran,
so the facts of a head of a `PLATFORM` repository require it alone and none of the names above (ADR-3826): a check of
the base that is renamed, or the setting `statuses` `aggregate`, would hold a name for ever."""


def controller() -> str | None:
    """The account whose `STATUS` counts: `<slug>[bot]` of the one GitHub App of DFX Agent
    (`agent_hub.dfx_app.identity`, the versioned `dfx_app.json`), which the CI controller acts as: it names
    `<slug>[bot]` of its App to the runner (`agent_runner.ci.controller`, `announce`;
    `agent_runner.ci.tasks.checks_login`) and opens the release pull requests as that App. None when the identity does
    not load: then no aggregate counts (ADR-3826 amendment of 2026-12-28)."""
    try:
        return f"{identity.load().slug}[bot]"
    except (identity.IdentityInvalid, OSError):
        return None


def platform_runs(repo: str) -> bool:
    """Whether the platform runs the light checks of `repo` itself (`PLATFORM`), its name in any case."""
    return repo_names.named(PLATFORM, repo)


def workflows_of(repo: str) -> tuple[str, ...]:
    """The light workflows of `repo` (module docstring)."""
    return repo_names.entry(LIGHT, repo) or ()


def runs_of(repo: str) -> tuple[str, ...]:
    """The workflow names of the light checks' runs of `repo` (`RUNS`), its name in any case."""
    return repo_names.entry(RUNS, repo) or ()


def takes_base(repo: str, workflow: str) -> bool:
    """Whether the light workflow takes the input `base` (`WITH_BASE`)."""
    return any(file == workflow and repo_names.named((name,), repo) for name, file in WITH_BASE)
