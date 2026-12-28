"""Whether a `github.workflow_dispatch` may run: the hub's decision (ADR-1259 section 3; rule E-76, ADR-820; check H4c
of `agent_hub.operations.register`).

A session starts a workflow only on the head branch of an open pull request of its own task, and only as the
repository's default branch held the workflow file as its own state (a workflow the branch itself changed or added is
refused). The hub never sees the parameters of an operation (they travel in the encrypted `operation.params` event)
and does not read GitHub, so it decides on the facts the registering device read at GitHub and names in the
registration (`dispatch_pull`, `contracts/api/device-operations.request.json`): the workgroup epoch, the link tags
(`crypto.pr_link_tag` of the repository and the number under that epoch's key, as a device registers a link,
`POST /v1/device/pr-links`) of every open pull request whose head is the branch `ref` of the repository itself, and the
fact `workflow` - whether the file on the head is one the default branch held as its own state (`same`), one the
branch changed or a state the default branch never held (`changed`), or one the branch added (`new`) - which
`agent_runner.github.dispatch` reads and refuses nothing by (ADR-1259 amendment of 2026-12-21). The hub matches the tags
against its own links of the task (`hub.pr_link`), never against a record of a device, and decides (`decide`, in this
order):

- registered without `dispatch_pull` (a runner that left the facts out): the hub cannot tell which pull request the
  branch belongs to, so it refuses (fail closed) with `MISSING_CODE`;
- `workflow` `changed` or `new`: a session never runs a workflow YAML that was changed outside the default branch, also
  not through a pull request stacked on another branch; a person dispatches it: `CODE` with the reason
  `workflow_changed` or `workflow_new`;
- `light` (a light check of the CI gate of ADR-902, `$defs/light` of `contracts/workflow-dispatch.json`, ADR-1478) of
  a task that has no working mode `coordinator` on, or while the switch `coordinator_light_on_push` is off: every other
  session gets its light checks from the gate after Review 1, so `CODE` with the reason `light_not_coordinated`
  (`light_allowed`: one lookup of the task's mode row, only for such a registration);
- no tag is a link of the task in its workgroup under that epoch - another task's pull request, a closed one the device
  did not report, a fork's branch, a branch without a pull request alike: `CODE` with the reason `not_own`;
- `workflow` missing or unknown with a matching tag: `MISSING_CODE` (fail closed).

All are `rejected` before anything is forwarded to a device, recorded in the task's operations and in the audit row
`operation.rejected` like every refusal; a refusal with `CODE` answers its reason (`dispatch_pull: {refused}`,
`refused_field`), so the session reads its sentence - also on a repetition, where it follows from the request and the
stored code alone (`replayed_refusal`): the hub checks the facts `workflow` and `light` before the tags; for `light`
a repetition reads the task's mode and the switch as they are then, and once they allow it, the tags as they are then
(a matching tag: the light rule refused it, none: `not_own`). An accepted dispatch carries
the tag the hub matched (`dispatch_pull: {tag}` of the answer), also on a repetition; the device carries out only a
dispatch whose answer names one of the tags it reported (`agent_runner.github.dispatch_facts`, `decision_missing`
otherwise).

The match is one statement per registration (`decide`, ADR-1191): at most `MAX_TAGS` probes of the primary key of
`hub.pr_link` with the tag in the index condition (`PROBE`), so its time does not grow with the links of the workgroup
or the task; `register` computes the
`Decision` once and reuses it for the refusal and for the answer, and a repetition looks it up once more only when it
was accepted (`tests/platform/hub/operations/test_dispatch_volume.py` checks its plan in every run and
measures it at a volume like production's).

A device that names false facts is not caught here, since the hub cannot see the parameters; a device that names none
is refused. A tag is keyed with the workgroup's current epoch: a link registered under an earlier epoch does not match
(as `milestone.link_pr`, ADR-1049 section 8).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import B64u32, Strict
from agent_hub.features import COORDINATOR_LIGHT_ON_PUSH, Switches

Connection = psycopg.Connection[Any]
TYPE = "github.workflow_dispatch"
CODE = "rights_denied"
LIGHT = "light_not_coordinated"
"""The reason of a refused light check of the CI gate (module docstring)."""
COORDINATED = "SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator' AND state = 'on'"
"""The task has the working mode `coordinator` on (one probe of the primary key of `hub.task_mode`)."""
MISSING_CODE = "params_invalid"
"""The refusal of a registration without `dispatch_pull`, or without a known fact `workflow` (module docstring)."""
MAX_TAGS = 20
"""The most tags of one registration (`contracts/api/device-operations.request.json`)."""
SAME = "same"
REASONS = {"changed": "workflow_changed", "new": "workflow_new"}
"""The facts `workflow` the hub refuses, with the reason it answers."""
NOT_OWN = "not_own"
PROBE = (
    "SELECT link.tag FROM unnest(%s::text[]) WITH ORDINALITY AS given (tag, position)"
    " CROSS JOIN LATERAL (SELECT found.tag, found.task_id FROM hub.pr_link AS found"
    " WHERE found.wg_id = %s AND found.epoch = %s AND found.tag = given.tag LIMIT 1) AS link"
    " WHERE link.task_id = %s ORDER BY given.position LIMIT 1"
)
"""The statement of `matched`: per given tag one probe of `pr_link_pkey` (`wg_id`, `epoch`, `tag`); `tag` is the key's
last column, so a probe finds at most one row."""


class DispatchFacts(Strict):
    """`dispatch_pull` of a registration (module docstring); `workflow` is read as any short text, so a missing or
    unknown value is the hub's refusal, not a malformed request."""

    epoch: Annotated[int, Field(ge=1, le=2**31 - 1)]
    tags: Annotated[list[B64u32], Field(max_length=MAX_TAGS)]
    workflow: Annotated[str, Field(max_length=32)] | None = None
    light: Literal[True] | None = None


@dataclass(frozen=True)
class Decision:
    """The hub's decision on one `github.workflow_dispatch` (module docstring): the error code and reason of a refusal,
    or the tag it matched."""

    code: str | None = None
    reason: str | None = None
    tag: str | None = None


def matched(connection: Connection, facts: DispatchFacts, *, wg_id: UUID, task_id: UUID) -> str | None:
    """The first tag of `facts` (in the order of the tags) that is a link of the task in its workgroup under the
    facts' epoch, None when none is: one statement that probes the primary key of `hub.pr_link` (`wg_id`, `epoch`,
    `tag`, all three in the index condition) once per tag - at most `MAX_TAGS` probes, whatever the number of links of
    the workgroup or the task. The probe is a `LATERAL` subquery with its own `LIMIT`, which the planner never pulls up
    into a join of the workgroup's links (`PROBE`)."""
    if not facts.tags:
        return None
    row = connection.execute(PROBE, (facts.tags, wg_id, facts.epoch, task_id)).fetchone()
    return None if row is None else str(row[0])


def light_allowed(connection: Connection, switches: Switches | None, task_id: UUID) -> bool:
    """A light check of the CI gate may start for the task (module docstring, ADR-1478): the switch
    `coordinator_light_on_push` is on and the task has the working mode `coordinator` on; no lookup while the switch is
    off."""
    if switches is None or not switches.enabled(COORDINATOR_LIGHT_ON_PUSH):
        return False
    return connection.execute(COORDINATED, (task_id,)).fetchone() is not None


def _refused_fact(facts: DispatchFacts, allowed: Callable[[], bool]) -> Decision | None:
    """The refusal by the facts the hub checks before the tags (module docstring): `workflow` `changed` or `new`, then
    `light` while a light check may not start for the task (`allowed`, read only for `light`); None otherwise."""
    if facts.workflow in REASONS:
        return Decision(code=CODE, reason=REASONS[facts.workflow])
    if facts.light and not allowed():
        return Decision(code=CODE, reason=LIGHT)
    return None


def decide(
    connection: Connection,
    operation_type: str,
    facts: DispatchFacts | None,
    *,
    wg_id: UUID,
    task_id: UUID,
    switches: Switches | None = None,
) -> Decision | None:
    """The decision of check H4c (module docstring), None for every other type; at most one lookup of the links and,
    for a light check, one of the task's mode."""
    if operation_type != TYPE:
        return None
    if facts is None:
        return Decision(code=MISSING_CODE)
    refused = _refused_fact(facts, lambda: light_allowed(connection, switches, task_id))
    if refused is not None:
        return refused
    tag = matched(connection, facts, wg_id=wg_id, task_id=task_id)
    if tag is None:
        return Decision(code=CODE, reason=NOT_OWN)
    if facts.workflow != SAME:
        return Decision(code=MISSING_CODE)
    return Decision(tag=tag)


def answer(decision: Decision | None) -> dict[str, Any]:
    """The field of an accepted answer (`{"dispatch_pull": {"tag": ...}}`), empty for every other type and while no
    tag matches any more (a link removed before a repetition: the device then has no decision)."""
    return {} if decision is None or decision.tag is None else {"dispatch_pull": {"tag": decision.tag}}


def refused_field(decision: Decision | None) -> dict[str, Any]:
    """The field of a refusal with `CODE` (`{"dispatch_pull": {"refused": <reason>}}`), empty otherwise."""
    if decision is None or decision.reason is None:
        return {}
    return {"dispatch_pull": {"refused": decision.reason}}


def replayed_refusal(
    operation_type: str,
    facts: DispatchFacts | None,
    decision: tuple[str, str | None],
    allowed: Callable[[], bool] = lambda: False,
    owned: Callable[[DispatchFacts], bool] = lambda _facts: False,
) -> Decision | None:
    """The reason of a repeated registration that H4c refused (`rejected` with `CODE`: no other check of a registration
    that names `dispatch_pull` rejects with that code), in the order of `decide`, since the hub keeps the code and not
    the reason: the fact `workflow` decides it when it was refused; then the fact `light` while a light check may not
    start for the task now (`allowed`, `light_allowed` as of the repetition); a light check that may start now was
    refused by the light rule when a tag of the task matches now (`owned`, `matched` as of the repetition: the tags are
    checked after `light`, so a matching tag was no cause), else no tag matched (`not_own`). None for every other type
    and decision - no lookup; `owned` is read only for a light check that may start now."""
    if operation_type != TYPE or facts is None or decision != ("rejected", CODE):
        return None
    refused = _refused_fact(facts, allowed)
    if refused is not None:
        return refused
    if facts.light and owned(facts):
        return Decision(code=CODE, reason=LIGHT)
    return Decision(code=CODE, reason=NOT_OWN)
