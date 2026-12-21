"""The light checks the coordinator has started on push (ADR-1478): the light workflow set of the CI gate of ADR-902 per
repository, the hub's copy of `$defs/light` of `contracts/workflow-dispatch.json` (the pairs a session's
`github.workflow_dispatch` names as light checks; a test keeps both equal). The hub sees the core repositories' pull
requests in the clear (ADR-1137), so the coordinator's job names the repository, the branch and these workflows.

`workflows_of(repo)`: the light workflows of a repository (its name in any case), none for another one.
`takes_base(repo, workflow)`: whether a light workflow also takes the input `base`, as its repository's gate passes it.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

LIGHT: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "dfxswiss/agent": ("platform-pr-check.yml", "platform-static.yml"),
        "dfxswiss/app": ("pr.yml",),
    }
)
"""The light workflows per repository (lower case), each a file name below `.github/workflows`."""
WITH_BASE: frozenset[tuple[str, str]] = frozenset({("dfxswiss/app", "pr.yml")})
"""The light workflows that also take the input `base`, the pull request's base branch, as the gate of their repository
passes it (DFXswiss/app's `ci-after-review-1.yml`: without it `pr.yml` runs the whole Jest suite instead of the tests
the change touches); every light workflow takes `pr` and `head`."""


def manual_retry(repo: str) -> bool:
    """The automatic jobs of this repository already allocate its whole per-update budget (ADR-1467)."""
    return repo.lower() == "dfxswiss/agent"


def workflows_of(repo: str) -> tuple[str, ...]:
    """The light workflows of `repo` (module docstring)."""
    return LIGHT.get(repo.lower(), ())


def takes_base(repo: str, workflow: str) -> bool:
    """Whether the light workflow takes the input `base` (`WITH_BASE`)."""
    return (repo.lower(), workflow) in WITH_BASE
