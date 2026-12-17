"""Only a person merges a release: the hub's refusal of `github.merge` (ADR-695, addendum of 2026-12-14 "github.merge
refuses every release"; check H3c of `agent_hub.operations.register`).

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

from agent_hub import compat
from agent_hub.auth.fields import Strict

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


SESSION_CODE = "rights_denied"
"""The refusal of every other `github.merge` of a session (`session_refusal`): a code every runner knows."""


def session_refusal(operation_type: str) -> str | None:
    """Sessions never merge (ADR-1433, the owner's words of 2026-12-16: "der claude session selbst sollte es nicht
    zustehen zu mergen, eigentlich ist das agent hub arbeit"): every `github.merge` that passed the release checks
    (`refusal`) is `denied` with `SESSION_CODE`, whatever the session's profile (also `merge` and the orchestrator
    session's). The hub merges a finished pull request itself (`agent_hub.automerge`), under a person's merge order
    (`agent_hub.automerge.orders`) or by its class; everything else a person merges."""
    return SESSION_CODE if operation_type == MERGE_TYPE else None


def refusal(operation_type: str, facts: ReleaseFacts | None) -> str | None:
    """The error code of the hub's refusal of a release merge, None when it does not refuse (module docstring)."""
    if operation_type != MERGE_TYPE:
        return None
    if facts is None:
        return OUTDATED_CODE
    if facts.base_release is not False or facts.head_release is not False:
        return CODE
    return None
