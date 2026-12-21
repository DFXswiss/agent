"""The release facts and the merge target of `github.merge` (ADR-695 addendum of 2026-12-14; the pattern of ADR-983;
ADR-1905).

Since ADR-1905 a `github.merge` of a session is the hub's merge request: the registration names the pull request and
head (`target_of`, `TARGET`) towards a hub that takes them (`hub_takes_target`), the hub asks its own merge request of
the person the session acts for and answers it (`ANSWER`), and the executor returns that answer; the device merges
nothing itself.

The hub refuses a merge into a release base or of a release pull request (`merge_release_base`,
`agent_hub.operations.releases`); the device only measures against the release branches the hub names:

- `branches_of`: the branches of a pull request as GitHub answers them, kept in the pre-check's data as `BRANCHES`;
- `release_names`: the release branches of the hub's desired state;
- `release_facts`: `merge_release` of the registration (`FACTS`), the branches measured against those names.

This module imports nothing of the runner: the registration (`agent_runner.operations.register`) and the pipeline
(`agent_runner.operations.pipeline`) read it without the chain of `agent_runner.github.merge`, which reaches back into
the pipeline (`merge` -> `keeper_migrations` -> `merge_base` -> `archives` -> `snapshot` -> `pipeline.existing`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TYPE = "github.merge"
BRANCHES = "merge_pull"
"""The key of the pull request's branches as the pre-check read them (`branches_of`) in the pre-check data; they stay
on the device, the hub gets only the facts (`release_facts`)."""
FACTS = "merge_release"
"""The key of the release facts in the registration (`agent_hub.operations.releases`)."""
TARGET = "merge_target"
"""The key of the pull request and head a `github.merge` asks the hub to merge (ADR-1905, `target_of`)."""
ANSWER = "merge_request"
"""The key of the hub's answer to an accepted `github.merge` in the registration answer and in the operation's
`checked` (ADR-1905): the hub's merge request, which the executor returns (`agent_runner.github.merge_answer`)."""
HUB_API = 8
"""The `limits.api` of a hub that takes `TARGET` and answers `ANSWER` (`agent_hub.operations.device_state`)."""


def hub_takes_target(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `TARGET` and asks its own merge request for it (`limits.api` 8 or more, ADR-1905)."""
    found = None if desired is None else desired.get("limits")
    api = found.get("api") if isinstance(found, Mapping) else None
    return type(api) is int and api >= HUB_API


def target_of(params: Mapping[str, Any]) -> dict[str, Any]:
    """`merge_target` of the registration (ADR-1905): the repository, number and head of the operation's parameters as
    the formal checks admitted them, the head in lower case. Read only, it decides nothing: the hub checks them against
    its own records."""
    return {
        "repo": str(params["repo"]),
        "number": int(params["number"]),
        "head_sha": str(params["head_sha"]).lower(),
    }


def _branch(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def branches_of(data: Mapping[str, Any], repo: str) -> dict[str, Any]:
    """The branches of a pull request in GitHub's answer `data`: `base_ref` and `head_ref` (None when they do not
    read) and `same_repo`, whether the head is a branch of `repo` itself (False for a fork and for a deleted fork, whose
    head names no repository; None when the repository does not read). Read only, it judges nothing."""
    head, base = data.get("head"), data.get("base")
    head = head if isinstance(head, dict) else {}
    base = base if isinstance(base, dict) else {}
    owner = head.get("repo", ...)
    name = owner.get("full_name") if isinstance(owner, dict) else None
    same: bool | None = None
    if owner is None:
        same = False
    elif isinstance(name, str):
        same = name.lower() == repo.lower()
    return {"base_ref": _branch(base.get("ref")), "head_ref": _branch(head.get("ref")), "same_repo": same}


def release_names(desired: Mapping[str, Any] | None) -> tuple[frozenset[str], frozenset[str]] | None:
    """The release branches the hub names in its desired state (`limits.release_bases`, `limits.release_heads`, without
    case), None from a hub that names none (an older hub, which takes no facts either)."""
    found = None if desired is None else desired.get("limits")
    if not isinstance(found, Mapping):
        return None
    bases, heads = found.get("release_bases"), found.get("release_heads")
    if not isinstance(bases, list) or not isinstance(heads, list):
        return None
    if not all(isinstance(name, str) for name in [*bases, *heads]):
        return None
    return frozenset(name.casefold() for name in bases), frozenset(name.casefold() for name in heads)


def release_facts(branches: object, names: tuple[frozenset[str], frozenset[str]]) -> dict[str, bool | None]:
    """`merge_release` of the registration (`agent_hub.operations.releases`): `base_release`, the base is one of the
    hub's release bases, and `head_release`, the head is a branch of the same repository named in its release heads -
    compared without case, each None when the branches (`branches_of`) do not tell. The device only measures against
    the hub's names; the hub refuses."""
    found = branches if isinstance(branches, Mapping) else {}
    bases, heads = names
    base_ref, head_ref, same = found.get("base_ref"), found.get("head_ref"), found.get("same_repo")
    base_release = base_ref.casefold() in bases if isinstance(base_ref, str) else None
    head_release: bool | None = None
    if isinstance(head_ref, str):
        named = head_ref.casefold() in heads
        head_release = False if not named or same is False else (True if same is True else None)
    return {"base_release": base_release, "head_release": head_release}
