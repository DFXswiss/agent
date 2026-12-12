"""The label `ci` only after a defect-free Review 1 of the current head: the hub's refusal (ADR-983, the owner's
decision of 2026-12-11; check H3a of `agent_hub.operations.register`).

No agent, task, subagent or bot of the platform adds the label `ci` (any case, with surrounding whitespace) to a pull
request or an issue unless a defect-free Review 1 comment names the pull request's current head. Removing `ci` is
always allowed, and so is keeping a `ci` the target already carries.

The hub never sees the parameters of an operation (they travel in the encrypted `operation.params` event) and does not
read GitHub, so it decides on the facts the registering device read at GitHub and names in plaintext (`label_ci` of
the registration, `contracts/api/device-operations.request.json`): `requested` (the labels the operation leaves contain
`ci`), `present` (the target carries `ci` now) and `review1` (a defect-free Review 1 comment names the pull request's
current head). It refuses before anything is forwarded to a device - `rejected` with `label_forbidden`, recorded in the
task's operations and in the audit row `operation.rejected` like every refusal:

- a type of `LABEL_TYPES` registered without `label_ci` (an older runner, or one that left the facts out): the hub
  cannot tell whether the labels add `ci`, so it refuses (fail closed) - whatever the operation changes;
- `label_ci` with `requested` not `false`, `present` not `true` and `review1` not `true`.

Facts are what a device reports (`agent_runner.github.label_ci`, which reads them and refuses nothing itself, KONZEPT
E-76 and E-78): a device that names false facts is not caught here, since the hub cannot see the parameters; a device
that names none is refused. The facts are read in the runner's pre-check, before the registration: a head pushed
between that read and the executor's write is not seen.
"""

from __future__ import annotations

from agent_hub.auth.fields import Strict

CODE = "label_forbidden"
LABEL_TYPES = frozenset({"github.create_issue", "github.update_issue", "github.update_pull_request", "web.request"})
"""Every operation type that can set labels: the `github.*` types with `labels` (a test compares them with the
contracts) and `web.request`, whose request with a vault item may reach a GitHub API (its facts: `requested` when the
request would put `ci` on an issue or pull request; it never carries a Review 1)."""


class LabelFacts(Strict):
    """`label_ci` of a registration (module docstring)."""

    requested: bool
    present: bool | None
    review1: bool | None


def refused(operation_type: str, facts: LabelFacts | None) -> bool:
    """Whether the hub refuses the operation for the label `ci` (module docstring)."""
    if operation_type not in LABEL_TYPES:
        return False
    if facts is None:
        return True
    return facts.requested is not False and facts.present is not True and facts.review1 is not True
