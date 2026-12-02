"""Records of a replaced agent, re-signed by its successor (ADR-082 sections 9.5 and 9.14).

Readers accept a record whose author is the owner, the owner's active, not revoked agent or a device the verified logs
entitle to the owner's `CK` - nothing else (ADR-082 section 9.5). When a new pairing replaces the user's agent, the
records the old agent wrote stop verifying; the user's client re-signs them with the rotation of `CK` that the
replacement owes (`credkey`: the primary records in the rotation, the further ones right after it,
`identities.rewrap_own`, `subscriptions.resign_replaced`, `mailboxes.resign_replaced`). A record already affected
before this was built is repaired once by the same step on demand, `REPAIR` (`credentials rotate --force`, which only
the user's own clients may run). Only the re-signer accepts such an author, and only:

- `replaced_agents`: an agent of the user that an `agent_add` (or the `agent` member of `genesis`/`accept`) of a higher
  generation of the same user removed at the same `seq` in a verified log of the user's orgs (`verify._add_agent`) -
  a revocation (`remove`: "Disconnect", `agents revoke`, the end of an orchestrator session, the removal of the user)
  has no successor at its `seq` and never counts. The chain of successors must end at an agent `revoked_agents` does
  not name. The agent's history ends at the signed `ts` of the earliest entry that removed it in any of these logs.
- `Resigner.key`: the signing key of such an agent for a record whose signed header `ts` is not later than that end;
  None for anybody else (the caller answers `author_not_writer`, as the reader does).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from agent_platform.account import Account
from agent_runner.crypto.encoding import b64u_decode, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import revoked_agents

REPAIR = "agent-platform credentials rotate --force"
"""What re-signs a record a replaced agent of the user wrote last (`next` of such an `unverifiable` record)."""


@dataclass(frozen=True)
class Replaced:
    """An agent its own replacement chain superseded: its signing key and the end of its history."""

    key: bytes
    ended: datetime


def replaced_agents(logs: Sequence[VerifiedLog], user: str) -> dict[str, Replaced]:
    """Agent ID -> `Replaced` for every agent of `user` replaced by its successor in the user's own chain (module
    docstring)."""
    revoked = revoked_agents([log.state for log in logs])
    successor: dict[str, str] = {}
    ended: dict[str, datetime] = {}
    keys: dict[str, str] = {}
    for log in logs:
        agents = [p for p in log.state.principals.values() if p.parent == user]
        for agent in agents:
            keys[agent.id] = agent.sig
            if agent.removed_seq is None:
                continue
            at = parse_time(cast(dict[str, Any], log.entries[agent.removed_seq]["body"])["ts"])
            ended[agent.id] = min(at, ended.get(agent.id, at))
            # one entry per `seq`: an agent that joined at the removal's `seq` replaced it there (a `remove` adds none)
            for other in agents:
                if other.joined_seq == agent.removed_seq and cast(int, other.gen) > cast(int, agent.gen):
                    successor[agent.id] = other.id
    found: dict[str, Replaced] = {}
    for replaced, follows in successor.items():
        last = follows
        while last in successor:  # generations only grow along the chain: it ends
            last = successor[last]
        if last not in revoked:
            found[replaced] = Replaced(b64u_decode(keys[replaced], 32), ended[replaced])
    return found


@dataclass
class Resigner:
    """The keys of replaced agents of the account's user whose records the actor re-signs (module docstring); the logs
    are read once, on first use."""

    account: Account
    _found: dict[str, Replaced] | None = field(default=None, repr=False)

    def replaced(self) -> dict[str, Replaced]:
        if self._found is None:
            self._found = replaced_agents(self.account.user_logs(), self.account.user_id)
        return self._found

    def key(self, author: object, ts: object) -> bytes | None:
        """The signing key of a replaced agent for a record it signed at `ts` within its history; None otherwise."""
        found = self.replaced().get(author) if isinstance(author, str) else None
        if found is None:
            return None
        try:
            signed = parse_time(ts)
        except CryptoError:
            return None
        return found.key if signed <= found.ended else None
