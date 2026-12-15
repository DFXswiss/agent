"""Whether the branch of a `github.workflow_dispatch` belongs to a pull request of the task: the hub's decision
(ADR-1259 section 3; rule E-76, ADR-820; check H4c of `agent_hub.operations.register`).

A session starts a workflow only on the head branch of an open pull request of its own task. The hub never sees the
parameters of an operation (they travel in the encrypted `operation.params` event) and does not read GitHub, so it
decides on the facts the registering device read at GitHub and names in the registration (`dispatch_pull`,
`contracts/api/device-operations.request.json`): the workgroup epoch and the link tags (`crypto.pr_link_tag` of the
repository and the number under that epoch's key, as a device registers a link, `POST /v1/device/pr-links`) of every
open pull request whose head is the branch `ref` of the repository itself (`agent_runner.github.dispatch`, which reads
them and refuses nothing by this rule). The hub matches them against its own links of the task (`hub.pr_link`), never
against a record of a device:

- `github.workflow_dispatch` registered without `dispatch_pull` (a runner that left the facts out): the hub cannot tell
  which pull request the branch belongs to, so it refuses (fail closed) with `MISSING_CODE`;
- no tag of `dispatch_pull` is a link of the task in its workgroup under that epoch - another task's pull request, a
  closed one the device did not report, a fork's branch, a branch without a pull request alike: `CODE`.

Both are `rejected` before anything is forwarded to a device, recorded in the task's operations and in the audit row
`operation.rejected` like every refusal (`refusal`). An accepted dispatch carries the tag the hub matched
(`dispatch_pull: {tag}` of the answer, `matched`), also on a repetition; the device carries out only a dispatch whose
answer names one of the tags it reported (`agent_runner.github.dispatch_facts`, `decision_missing` otherwise).

A device that names false tags is not caught here, since the hub cannot see the parameters; a device that names none
is refused. A tag is keyed with the workgroup's current epoch: a link registered under an earlier epoch does not match
(as `milestone.link_pr`, ADR-1049 section 8).
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import B64u32, Strict

Connection = psycopg.Connection[Any]
TYPE = "github.workflow_dispatch"
CODE = "rights_denied"
MISSING_CODE = "params_invalid"
"""The refusal of a registration without `dispatch_pull` (module docstring)."""
MAX_TAGS = 20
"""The most tags of one registration (`contracts/api/device-operations.request.json`)."""


class DispatchFacts(Strict):
    """`dispatch_pull` of a registration (module docstring)."""

    epoch: Annotated[int, Field(ge=1, le=2**31 - 1)]
    tags: Annotated[list[B64u32], Field(max_length=MAX_TAGS)]


def matched(connection: Connection, facts: DispatchFacts, *, wg_id: UUID, task_id: UUID) -> str | None:
    """The first tag of `facts` (in the order of the tags) that is a link of the task in its workgroup under the
    facts' epoch, None when none is."""
    if not facts.tags:
        return None
    row = connection.execute(
        "SELECT tag FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND task_id = %s AND tag = ANY(%s)"
        " ORDER BY array_position(%s, tag) LIMIT 1",
        (wg_id, facts.epoch, task_id, facts.tags, facts.tags),
    ).fetchone()
    return None if row is None else str(row[0])


def refusal(
    connection: Connection, operation_type: str, facts: DispatchFacts | None, *, wg_id: UUID, task_id: UUID
) -> str | None:
    """The error code of the hub's refusal (module docstring), None when it does not refuse."""
    if operation_type != TYPE:
        return None
    if facts is None:
        return MISSING_CODE
    return CODE if matched(connection, facts, wg_id=wg_id, task_id=task_id) is None else None


def answer(
    connection: Connection, operation_type: str, facts: DispatchFacts | None, *, wg_id: UUID, task_id: UUID
) -> dict[str, Any]:
    """The field of an accepted answer (`{"dispatch_pull": {"tag": ...}}`), empty for every other type and while no
    tag matches any more (a link removed before a repetition: the device then has no decision)."""
    if operation_type != TYPE or facts is None:
        return {}
    tag = matched(connection, facts, wg_id=wg_id, task_id=task_id)
    return {} if tag is None else {"dispatch_pull": {"tag": tag}}
