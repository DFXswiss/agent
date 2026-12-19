"""The seam of the release gate to the sealed mailbox of ADR-849 (its steps 4 and 5: deploy targets and their entries).

The release gate needs two facts the mailbox keeps, and only these two:

- `device_signing_key(connection, wg, target)`: the raw 32-byte Ed25519 signing key of the device of deploy target
  `target` of workgroup `wg` - the key the device signs its proposals with in the namespace `dfx-deploy-proposal` -,
  None when the workgroup has no such live target.
- `proposal_meta(connection, wg, target, seq)`: the header metadata of the proposal entry `seq` of that target
  (`meta.request`, the SHA-256 of the proposed text, and `meta.not_after`), None when no proposal entry of that target
  and sequence number exists in this workgroup. The hub opens no box: the browser sends the text and the device's
  signature it read from the reader's box, and the gate checks them against this metadata and this key
  (`approvals`).

The mailbox is the pull request #1827 (`agent_hub.deploy.targets`, `hub.deploy_entry`); `Mailbox` reads it. This
module takes it once that module is part of the hub (`built`); without it the source is `Unbuilt`, which knows no target
and no entry, so every approval is refused `proposal_unknown` (fail-closed). Both reads run inside a request, each one
statement by a primary key (ADR-1191).
"""

from __future__ import annotations

import importlib
import importlib.util
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True)
class ProposalMeta:
    """The header metadata of one proposal entry: the request ID (64 lower-case hex) and its `not_after` (UTC)."""

    request: str
    not_after: datetime


class Source(Protocol):
    def device_signing_key(self, connection: Any, wg: UUID, target: UUID) -> bytes | None: ...

    def proposal_meta(self, connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None: ...


class Unbuilt:
    """No mailbox yet: no target, no entry (module docstring)."""

    def device_signing_key(self, connection: Any, wg: UUID, target: UUID) -> bytes | None:
        return None

    def proposal_meta(self, connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None:
        return None


MAILBOX_MODULE = "agent_hub.deploy.targets"
"""The deploy targets of ADR-849 steps 4 and 5 (#1827): `load(connection, id)` answers a `Target` with `wg_id` and
`device_sig_raw`, or None; their entries are `hub.deploy_entry`."""
PROPOSAL = (
    "SELECT request, not_after FROM hub.deploy_entry WHERE target_id = %s AND seq = %s AND wg_id = %s"
    " AND kind = 'proposal'"
)
"""The metadata of one proposal entry: one row by the primary key `(target_id, seq)` of `hub.deploy_entry`."""


class Mailbox:
    """The sealed mailbox of ADR-849 (#1827): the device key of a live target of the workgroup (a retired one or one of
    another workgroup is unknown) and the `request` and `not_after` its proposal entry `seq` keeps."""

    def __init__(self, module: Any) -> None:
        self._targets = module

    def device_signing_key(self, connection: Any, wg: UUID, target: UUID) -> bytes | None:
        found = self._targets.load(connection, target)
        if found is None or found.retired_at is not None or found.wg_id != wg:
            return None
        return bytes(found.device_sig_raw)

    def proposal_meta(self, connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None:
        row = connection.execute(PROPOSAL, (target, seq, wg)).fetchone()
        return None if row is None else ProposalMeta(str(row[0]), row[1])


def built() -> Source:
    """The mailbox once its module is part of the hub (#1827 merged), else the fail-closed `Unbuilt`."""
    if importlib.util.find_spec(MAILBOX_MODULE) is None:
        return Unbuilt()
    return Mailbox(importlib.import_module(MAILBOX_MODULE))


class _InUse:
    source: Source | None = None


def configure(source: Source | None = None) -> None:
    """Set the mailbox's source (tests); `None` restores the shipped one (`built`)."""
    _InUse.source = source


def _source() -> Source:
    if _InUse.source is None:
        _InUse.source = built()
    return _InUse.source


def device_signing_key(connection: Any, wg: UUID, target: UUID) -> bytes | None:
    """The device signing key of the workgroup's deploy target (module docstring)."""
    found = _source().device_signing_key(connection, wg, target)
    return None if found is None or len(found) != 32 else bytes(found)


def proposal_meta(connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None:
    """The metadata of the target's proposal entry `seq` in the workgroup (module docstring)."""
    return _source().proposal_meta(connection, wg, target, seq)
