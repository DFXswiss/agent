"""Outbox item of the agents area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-037 `BASE_KINDS`).

- `orchestrator_claim` (`device:session`: the session must run on the pushing device, else `404 not_found` /
  `403 forbidden`; ADR-320 section 4): what the device measured of the claim of the session's active orchestrator in
  the session's VM (`agents.orchestrator.report_claim`). A claim that is `lost` revokes the agent in the push: the
  streams of its key are closed and the device is hinted after the commit (the guest ends the orchestrator, step
  `revoked`), as at the end of a session (`agent_hub.sessions.transitions`). A report after which the device state
  orders the restore (`missing` and kept, the session runs: step `restore` of `orchestrator.pending`) hints the device
  too, so the restore does not wait for its next reconcile.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from agent_hub.agents import orchestrator
from agent_hub.agents.keys import key_id_of
from agent_hub.outbox.base import Handler, ItemContext, moment
from agent_hub.outbox.bodies import OrchestratorClaimBody


def orchestrator_claim(item: ItemContext, body: OrchestratorClaimBody) -> None:
    """Store the measured claim (module docstring)."""
    report = orchestrator.ClaimReport(
        session_id=UUID(str(body.session_id)),
        pairing_id=UUID(str(body.pairing_id)),
        claim=body.claim,
        kept=body.kept,
        outcome=body.outcome,
        at=moment(body.at),
    )
    revoked = orchestrator.report_claim(item.connection, item.device, report, item.now)
    if revoked is not None:
        user, agent = revoked
        item.effects.close_keys(user, [key_id_of(agent)])
    elif not _restore_ordered(item, report.session_id):
        return
    item.effects.hint(item.device, orchestrator.HINT, {"session_id": str(report.session_id)})


def _restore_ordered(item: ItemContext, session_id: UUID) -> bool:
    """Whether the device state now orders the restore of the session's orchestrator (`orchestrator.pending`, step
    `restore`): the device is hinted, so the restore does not wait for its next reconcile."""
    work = orchestrator.pending(item.connection, item.device, item.now)
    return any(entry["session_id"] == str(session_id) and entry["step"] == "restore" for entry in work)


HANDLERS: Mapping[str, Handler] = {"orchestrator_claim": orchestrator_claim}
BASE_KINDS = frozenset({"orchestrator_claim"})
"""This area's handler is the base handler of the kind (`agent_hub.outbox.chains`, ADR-037)."""
