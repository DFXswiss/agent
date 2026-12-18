"""The release profile of a repository and the stage of a pull request on it (ADR-1658 decision 2).

The profile follows only from the repository's trusted state, never from its name: the normalized
`.github/pr-guard.json` of the default branch (`agent_hub.automerge.rules.guard_config.load_pr_guard_config`; `{}`
when the file is absent, None when it does not read), the default branch, and whether the approval policy removed the
repository's guard (`agent_hub.automerge.rules.policy.Policy.guard_removed`).

- `three_stage`: the file excludes both `staging` and `main` from A38 (`a38.exclude`): the path is
  `<default>` -> `staging` -> `main`, the release pull requests of `auto-release-pr.yaml`.
- `two_stage`: the file excludes `main` but not `staging`: the path is `<default>` -> `main` (a repository without
  staging: `auto-release-pr.yaml` opens the release pull request `develop` -> `main`, and its check
  `main-from-develop.yml` refuses every other head into `main`).
- `main_direct`: no file and the default branch is `main`: a repository whose rules let its changes go to `main`
  itself, with no CI and no A38 guard. Its pull requests are assessed (the mandate allows no direct write any more),
  but no CI is required and every merge needs a person's order.
- `undeclared`: anything else - a file that does not read, no file on another default branch, a scope that names no
  release base. Fails closed: the stage of every pull request is `unknown`.

`ci_required` is whether the trusted lifecycle names required workflows; it decides nothing for the staged profiles,
whose checks rule stays that of auto-merge (every check of the head ran and passed, nothing ran is `none` and fails),
and lets `main_direct` pass a head on which nothing ran.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

STAGING = "staging"
MAIN = "main"
RELEASE_BASES = (STAGING, MAIN)


@dataclass(frozen=True)
class Profile:
    """The release profile of one repository (module docstring)."""

    kind: str
    default_branch: str
    path: tuple[tuple[str, str], ...]
    """The release pull requests of the path as `(head, base)`, in their order."""
    ci_required: bool
    guard_source: str
    """Where the verdict on A38 comes from: `approval` (the gate's check run), `status` (a guard workflow's commit
    status) or `none` (`main_direct`, `undeclared`)."""
    auto_ready: bool
    reason: str

    def release_of(self, head_ref: str, base_ref: str) -> bool:
        """Whether `head_ref` into `base_ref` is a release pull request of the path."""
        return (head_ref, base_ref) in self.path


def _excluded(config: Mapping[str, Any]) -> frozenset[str]:
    a38 = config.get("a38")
    exclude = a38.get("exclude") if isinstance(a38, Mapping) else None
    return frozenset(item for item in exclude if isinstance(item, str)) if isinstance(exclude, list) else frozenset()


def _lifecycle(config: Mapping[str, Any]) -> tuple[bool, bool]:
    """`(ci_required, auto_ready)` of the trusted lifecycle."""
    lifecycle = config.get("lifecycle")
    if not isinstance(lifecycle, Mapping) or lifecycle.get("enabled") is not True:
        return False, False
    required = lifecycle.get("required_workflows")
    return isinstance(required, list) and bool(required), lifecycle.get("auto_ready") is True


Path = tuple[tuple[str, str], ...]


def _without_file(default_branch: str) -> tuple[str, Path, str]:
    if default_branch == MAIN:
        return (
            "main_direct",
            (),
            "no trusted .github/pr-guard.json and the default branch main: changes go to main itself",
        )
    return "undeclared", (), "no trusted .github/pr-guard.json on a default branch other than main"


def _path(config: Mapping[str, Any] | None, default_branch: str) -> tuple[str, Path, str]:
    """`(kind, path, reason)` of the profile (module docstring)."""
    if config is None:
        return "undeclared", (), "the trusted .github/pr-guard.json did not read"
    if not config:
        return _without_file(default_branch)
    if default_branch in RELEASE_BASES:
        return "undeclared", (), f"the default branch {default_branch} is a release base"
    excluded = _excluded(config)
    if STAGING in excluded and MAIN in excluded:
        path = ((default_branch, STAGING), (STAGING, MAIN))
        return "three_stage", path, "a38.exclude names staging and main: the path runs through staging"
    if MAIN in excluded:
        reason = "a38.exclude names main but not staging: the path goes from the default branch to main"
        return "two_stage", ((default_branch, MAIN),), reason
    return "undeclared", (), "a38.exclude names no release base"


def profile_of(config: Mapping[str, Any] | None, default_branch: str, *, guard_removed: bool) -> Profile:
    """The profile of a repository (module docstring)."""
    kind, path, reason = _path(config, default_branch)
    if not config:
        return Profile(kind, default_branch, path, False, "none", False, reason)
    ci_required, auto_ready = _lifecycle(config)
    guard = "approval" if guard_removed else "status"
    return Profile(kind, default_branch, path, ci_required, guard, auto_ready, reason)


def stage_of(profile: Profile, head_ref: str, base_ref: str, *, same_repo: bool) -> str:
    """The stage of a pull request on the profile (contract, "Stage"). Branch names compare exactly, as the release
    automation names them; a case variant of a release branch is no release branch and stays `unknown` when it targets
    a release base."""
    if profile.kind == "main_direct":
        return "main_direct" if base_ref == profile.default_branch else "unknown"
    if profile.kind == "undeclared":
        return "unknown"
    if profile.release_of(head_ref, base_ref):
        if not same_repo:
            return "unknown"
        return "release_staging" if base_ref == STAGING else "release_main"
    release_heads = {head for head, _base in profile.path} | {base for _head, base in profile.path}
    if base_ref in RELEASE_BASES or head_ref in release_heads:
        return "unknown"
    return "feature"
