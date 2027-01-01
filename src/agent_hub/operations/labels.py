"""The label `ci` only after a defect-free Review 1 of the current head: the hub's refusal (ADR-983, the owner's
decision of 2026-12-11; check H3a of `agent_hub.operations.register`).

No agent, task, subagent or bot of the platform adds the label `ci` (any case, with surrounding whitespace) to a pull
request or an issue unless a defect-free Review 1 comment names the pull request's current head. Removing `ci` is
always allowed, and so is keeping a `ci` the target already carries.

The hub never sees the parameters of an operation (they travel in the encrypted `operation.params` event) and does not
read GitHub, so it decides on the facts the registering device read at GitHub and names in plaintext (`label_ci` of
the registration, `contracts/api/device-operations.request.json`): `requested` (the labels the operation leaves contain
`ci`), `present` (the target carries `ci` now) and `review1` (a defect-free Review 1 comment names the pull request's
current head). It refuses before anything is forwarded to a device - `rejected`, recorded in the task's operations and
in the audit row `operation.rejected` like every refusal (`refusal`):

- a type of `LABEL_TYPES` registered without `label_ci` (an older runner, or one that left the facts out): the hub
  cannot tell whether the labels add `ci`, so it refuses (fail closed) - whatever the operation changes - with
  `OUTDATED_CODE`, `runner_outdated` (`agent_hub.compat`, the field `label_ci` is `OUTDATED` there: letting it pass
  would let a runner older than ADR-983 add `ci`). The device reads it in the form it knows (`compat.device_code`): a
  runner older than ADR-983 sends no facts and knows neither `label_forbidden` nor `runner_outdated` - its decision
  parser refuses an unknown code as an invalid answer and retries it until the operation expires as `hub_unreachable`
  after ten minutes (the production incident of 2026-12-14, 08:03-09:20 UTC: every `github.update_pull_request` and
  `github.update_issue` of the outdated runners expired that way) -, so it gets `params_invalid`, a code of the closed
  list every runner knows;
- `label_ci` with `requested` not `false`, `present` not `true` and `review1` not `true`: `label_forbidden` (`CODE`),
  for every session but the main session of a hosted orchestrator. That one acts for its person with full access, and
  the person sets `ci` at any time (ADR-4749, group C): the hub refuses it nothing here (`full_access`). Whether it sets
  the label without an order is a working rule of its mission, not a refusal;
- `label_ci` with `person` `true`: `label_forbidden` as well, whatever the other facts say. `person` says that the
  labels name `waits-for:<login>` (any case, with surrounding whitespace), so the operation would write on GitHub who
  waits for whom. That stands only on agent.dfx.swiss (`agent_hub.personwaits`, #3317), so no operation sets such a
  label or keeps it;
- `label_ci` without `person` (a runner from before #3317, which knows no `limits.api` 19): the hub cannot tell whether
  the labels name a person, so it refuses like a registration without `label_ci`, with `OUTDATED_CODE`, whatever the
  other facts say. The contract keeps `person` optional, so such a runner gets this answer and no `request_invalid`.

Facts are what a device reports (`agent_runner.github.label_ci`, which reads them and refuses nothing itself, KONZEPT
E-76 and E-78): a device that names false facts is not caught here, since the hub cannot see the parameters; a device
that names none is refused. The facts are read in the runner's pre-check, before the registration: a head pushed
between that read and the executor's write is not seen.

While the switch `records_decide` is on, the device takes `review1` for a listed coordinated core repository from the
hub's own count of the head's Review 1 record (`GET /v1/device/core-reviews/...`, `agent_hub.pulls.device_reviews`)
instead of the comments, and names it unknown when that read fails; this check stays as it is
(docs/platform/pull-request-records.md, "What ends when the comments end").
"""

from __future__ import annotations

from collections.abc import Callable

from agent_hub import compat
from agent_hub.auth.fields import Strict

CODE = "label_forbidden"
OUTDATED_CODE = compat.CODE
"""The refusal of a registration without `label_ci` or its `person` (module docstring): `runner_outdated`, which a
device that does not know it reads as `params_invalid` (`compat.FALLBACK`), the code a guest without ADR-983 gets for
`label_forbidden` as well (`agent_runner.subagents.guest_features.LABEL_CODES`)."""
LABEL_TYPES = frozenset({"github.create_issue", "github.update_issue", "github.update_pull_request", "web.request"})
"""Every operation type that can set labels: the `github.*` types with `labels` (a test compares them with the
contracts) and `web.request`, whose request with a vault item may reach a GitHub API (its facts: `requested` when the
request would put `ci` on an issue or pull request; it never carries a Review 1)."""


class LabelFacts(Strict):
    """`label_ci` of a registration (module docstring)."""

    requested: bool
    present: bool | None
    review1: bool | None
    person: bool = False
    """Read only when the registration names it (`model_fields_set`): without it the hub refuses (`refusal`)."""


def refused(operation_type: str, facts: LabelFacts | None) -> bool:
    """Whether the hub refuses the operation of an ordinary session for a label (module docstring)."""
    return refusal(operation_type, facts) is not None


def refusal(
    operation_type: str, facts: LabelFacts | None, *, full_access: Callable[[], bool] = lambda: False
) -> str | None:
    """The error code of the hub's refusal for a label, None when it does not refuse (module docstring):
    `OUTDATED_CODE` without the facts or without `person`, `CODE` on facts that would add `ci` or name a person.
    `full_access` says whether the session is the main session of a hosted orchestrator; it is asked only when `ci`
    would be refused otherwise."""
    if operation_type not in LABEL_TYPES:
        return None
    if facts is None or "person" not in facts.model_fields_set:
        return OUTDATED_CODE
    if facts.person:
        return CODE
    if facts.requested is False or facts.present is True or facts.review1 is True or full_access():
        return None
    return CODE
