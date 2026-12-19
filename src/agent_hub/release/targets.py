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

The mailbox is built in a pull request of its own. Until it is wired here, the source is `Unbuilt`, which knows no
target and no entry, so every approval is refused `proposal_unknown` (fail-closed). Wiring it is one change: `configure`
with the mailbox's source at the hub's start, or replacing `Unbuilt`'s two reads by the mailbox's own statements. Both
reads run inside a request: each must be one indexed statement (ADR-1191).
"""

from __future__ import annotations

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


class _InUse:
    source: Source = Unbuilt()


def configure(source: Source | None = None) -> None:
    """Set the mailbox's source (`None` restores the fail-closed `Unbuilt`)."""
    _InUse.source = Unbuilt() if source is None else source


def device_signing_key(connection: Any, wg: UUID, target: UUID) -> bytes | None:
    """The device signing key of the workgroup's deploy target (module docstring)."""
    found = _InUse.source.device_signing_key(connection, wg, target)
    return None if found is None or len(found) != 32 else bytes(found)


def proposal_meta(connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None:
    """The metadata of the target's proposal entry `seq` in the workgroup (module docstring)."""
    return _InUse.source.proposal_meta(connection, wg, target, seq)
