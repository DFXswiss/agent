"""A release is never merged through `github.merge`: the hub's refusal of a release (ADR-695, addendum of 2026-12-14
"github.merge refuses every release"; check H3c of `agent_hub.operations.register`), and the facts every other
`github.merge` needs to become the hub's merge request (`MergeTarget`, ADR-1905, check H3d).

The release pull request #1223 (`develop` -> `staging`) was merged by the platform's GitHub identity. The owner
ordered that the platform refuses every such merge. A release is a pull request whose base is one of `RELEASE_BASES`,
or whose head is one of `RELEASE_HEADS` in the same repository, into any base; branch names compare without case.

The hub never sees the parameters of an operation and does not read GitHub, so it decides - as for the label `ci`
(ADR-983, `agent_hub.operations.labels`, the mechanism reused here) - on the facts the registering device read at
GitHub and names in plaintext (`merge_release` of the registration, `contracts/api/device-operations.request.json`):
`base_release` (the base is one of the names the hub sends in `limits.release_bases`) and `head_release` (the head is a
branch of the same repository named in `limits.release_heads`), each null when it could not be read. The device only
measures against the names this hub sends (`agent_hub.operations.device_state`); it refuses nothing itself. The hub
refuses before anything is forwarded to a device:

- a `github.merge` registered without `merge_release` (an older runner, or one without the names): `OUTDATED_CODE`,
  `runner_outdated` (fail closed); a device that does not know that code reads `rights_denied`, a code every runner
  knows (`agent_hub.compat`, the `fallback` of `merge_release`: a runner older than this change would retry an unknown
  code until the operation expires, as with `label_forbidden` on 2026-12-14);
- `merge_release` whose `base_release` or `head_release` is not `false`: `CODE` (a fact that could not be read
  refuses as well).

Right before its merge call the executor reads the pull request again and carries out the merge only while the facts
are the ones it reported (`agent_runner.github.merge`), so a pull request retargeted after the hub's check is not
merged. The hub's own auto-merge never orders a release either (`agent_hub.automerge.conditions`, reason
`release_base`, with the same names).
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StringConstraints

from agent_hub import compat
from agent_hub.auth.fields import B64u32, Strict

CODE = "merge_release_base"
OUTDATED_CODE = compat.CODE
"""The refusal of a `github.merge` registered without `merge_release` (module docstring): `runner_outdated`, which a
device that does not know it reads as `rights_denied`."""
MERGE_TYPE = "github.merge"
RELEASE_BASES = ("staging", "main")
"""The bases of the release path: the platform merges no pull request into them."""
RELEASE_HEADS = ("develop", "staging", "main")
"""The branches of the release path: a pull request from one of them in the same repository is a release."""


class ReleaseFacts(Strict):
    """`merge_release` of a registration (module docstring)."""

    base_release: bool | None
    head_release: bool | None


class PullTag(Strict):
    """The link tag of a pull request under the workgroup's key of `epoch` (`crypto.pr_link_tag`), as a link row names
    it (`hub.pr_link`)."""

    epoch: Annotated[int, Field(ge=1, le=2**31 - 1)]
    tag: B64u32


class MergeTarget(Strict):
    """`merge_target` of a registration (ADR-1905): the pull request and the exact head a session's `github.merge` asks
    the hub to merge, in plaintext because the hub never sees the parameters, and the pull request's link tag, by which
    the hub reads the person's opt-out of the link. The hub asks its own merge request for them
    (`agent_hub.merging.requests.for_task`); the device decides nothing."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$", max_length=201)]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    pull: PullTag


def refusal(operation_type: str, facts: ReleaseFacts | None, target: MergeTarget | None = None) -> str | None:
    """The error code of the hub's refusal of a `github.merge` before it asks its merge request, None when it does not
    refuse (module docstring): `OUTDATED_CODE` without the release facts or without `target` (a runner before ADR-1905,
    which would merge on the device itself: fail closed), `CODE` for a release.

    A session is no longer refused for being a session (ADR-1905, the owner's decision of 2026-12-21, superseding the
    session refusal of ADR-1433): a `github.merge` that passes these checks becomes the hub's merge request of the
    person the session acts for (check H3d of `agent_hub.operations.register`), and only the hub's executor merges."""
    if operation_type != MERGE_TYPE:
        return None
    if facts is None:
        return OUTDATED_CODE
    if facts.base_release is not False or facts.head_release is not False:
        return CODE
    if target is None:
        return OUTDATED_CODE
    return None
