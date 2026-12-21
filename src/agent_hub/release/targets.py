"""The release gate's reads of the sealed mailbox of ADR-849 (#1827: `agent_hub.deploy.targets`, `hub.deploy_entry`).

The release gate needs two facts the mailbox keeps, and only these two:

- `device_signing_key(connection, wg, target)`: the raw 32-byte Ed25519 signing key of the device of deploy target
  `target` (`Target.device_sig_raw`) - the key the device signs its proposals with in the namespace
  `dfx-deploy-proposal` -, None when the target is unknown, retired or of another workgroup.
- `proposal_meta(connection, wg, target, seq)`: the plaintext metadata the hub keeps of the proposal entry `seq` of that
  target (`request`, the SHA-256 of the proposed text, and `not_after`), None when no proposal entry of that target and
  sequence number exists in this workgroup. The hub opens no box: the browser sends the text and the device's
  signature it read from the reader's box, and the gate checks them against this metadata and this key (`approvals`).

Neither decides alone: the gate counts only the one target the trusted configuration of the hub's host binds, with
exactly its configured device key (`gate.trusted_target`, `release.trust`). Both reads run inside a request, each one
statement by a primary key (ADR-1191).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.deploy import targets as deploy_targets

PROPOSAL = (
    "SELECT request, not_after FROM hub.deploy_entry WHERE target_id = %s AND seq = %s AND wg_id = %s"
    " AND kind = 'proposal'"
)
"""The metadata of one proposal entry: one row by the primary key `(target_id, seq)` of `hub.deploy_entry`."""


@dataclass(frozen=True)
class ProposalMeta:
    """The header metadata of one proposal entry: the request ID (64 lower-case hex) and its `not_after` (UTC)."""

    request: str
    not_after: datetime


def device_signing_key(connection: Any, wg: UUID, target: UUID) -> bytes | None:
    """The device signing key of the workgroup's live deploy target (module docstring)."""
    found = deploy_targets.load(connection, target)
    if found is None or found.retired or found.wg_id != wg:
        return None
    key = found.device_sig_raw
    return key if len(key) == 32 else None


def proposal_meta(connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None:
    """The metadata of the target's proposal entry `seq` in the workgroup (module docstring)."""
    row = connection.execute(PROPOSAL, (target, seq, wg)).fetchone()
    return None if row is None else ProposalMeta(str(row[0]), row[1])
