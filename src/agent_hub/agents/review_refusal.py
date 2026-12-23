"""The reason of a refused reviewer of the second program (DFXswiss/intern#787 item 2; ADR-1882 section 4).

A `subagent.request` for the reviewer of a base's preferred Review 2 model (`agent_hub.agents.review_child`) is refused
`combination_unavailable` for one of three reasons, and the session and the task's attention name it instead of the
code's generic sentence:

- `logs_read` - the task read production logs (ADR-775 section 3: its sessions stay with Anthropic, so it gets no
  session of another provider, also not as a reviewer; `review_child.LOGS`);
- `credential_missing` - neither the task's organization holds a subscription of the program's family nor the task
  owner an own record of it (`review_child.CREDENTIAL`);
- `no_device` - no device but the parent's takes the child: none announces the program's runtime and `capacity.move`
  with room for it, or the task keeps its children with their parent - a dedicated Mac, a workgroup with one VM per
  task (`agent_hub.operations.placement.device_for` with the runtime, ADR-1882 amendment of 2026-12-21).

The registration writes the reason into the operation's own row (`hub.operation.refusal_reason`, migration
20261223105840_operation_refusal_reason) in the transaction that writes the decision, so its repetition answers it
again and the task's attention reads it from the row it reads anyway (`agent_hub.attention.store`, rule 3b) - no
statement of its own (ADR-1191). The error code stays `combination_unavailable` (the closed list of
`contracts/enums/operation-error-codes.json` is unchanged): the reason travels as the answer's field `FIELD`
(`{"review2_refused": {"reason": ...}}`), only to a device whose runner announced `FEATURE` - the parser of an older
runner refuses an unknown field of the answer, and that runner keeps reading the code's sentence.
"""

from __future__ import annotations

from typing import Any

from agent_hub.agents import review_child
from agent_hub.device.features import REVIEW2_REFUSAL

LOGS_READ, CREDENTIAL_MISSING, NO_DEVICE = "logs_read", "credential_missing", "no_device"
REASONS = (LOGS_READ, CREDENTIAL_MISSING, NO_DEVICE)
"""The closed list of reasons (the check of `hub.operation.refusal_reason`, the answer's enum)."""
FIELD = "review2_refused"
"""The field of the registration answer that names the reason (`contracts/api/device-operations.response.json`)."""
FEATURE = REVIEW2_REFUSAL
"""The feature token of a runner that reads `FIELD` (`agent_runner.sync.ws.FEATURES`)."""
_OF_DETAIL = {review_child.LOGS: LOGS_READ, review_child.CREDENTIAL: CREDENTIAL_MISSING}


def of(refused: review_child.Refused) -> str:
    """The reason of a refusal of `review_child.decide` (module docstring); a detail this release does not name reads
    as a missing credential, the refusal's other case."""
    return _OF_DETAIL.get(refused.detail, CREDENTIAL_MISSING)


def answer(reason: str | None, *, announced: bool) -> dict[str, Any]:
    """The field `FIELD` of a refusal with a reason, for a device that `announced` `FEATURE`; empty otherwise."""
    if reason is None or not announced:
        return {}
    return {FIELD: {"reason": reason}}
