"""Records of a replaced agent, re-signed by its successor (ADR-082 sections 9.5 and 9.14).

Readers accept a record whose author is the owner, the owner's active, not revoked agent or a device the verified logs
entitle to the owner's `CK` - nothing else (ADR-082 section 9.5). When a new pairing replaces the user's agent, the
records the old agent wrote stop verifying; the user's client re-signs them with the rotation of `CK` that the
replacement owes. The primary records follow the rotation's own rule of section 9.5 (`credkey._author_key`, unchanged:
the records of every former agent of the user are re-signed, those of a device that lost eligibility dropped). The
further records - which section 9.5 did not reach - follow right after it (`identities.rewrap_own`,
`subscriptions.resign_replaced`, `mailboxes.resign_replaced`), and only under this narrower rule, so that nothing is
widened for an agent the person revoked (section 9.14). A record already affected before this was built is repaired
once by the same step on demand, `REPAIR` (`credentials rotate --force`, which only the user's own clients may run).

- `replaced_agents`: an agent of the user that an `agent_add` (or the `agent` member of `genesis`/`accept`) of a higher
  generation of the same user removed at the same `seq` in a verified log of the user's orgs (`verify._add_agent`), and
  that no removal by its owner (`removed_by_owner`: "Disconnect", `agents revoke`, leaving, the end of an orchestrator
  session) ended before that replacement in any log - a `remove` has no successor at its `seq`, and a clean-up removal
  after the replacement (a stale entry of another log) does not count against it. The chain of successors must end at
  an agent `revoked_agents` does not name. The agent's history ends at the signed `ts` of the earliest entry that
  removed it in any of these logs.
- `Resigner.key`: the signing key of such an agent for a record whose signed header `ts` is not later than that end,
  with the clock margin `SKEW` between the two signers (the confirming client's and the agent's); None for anybody
  else (the caller answers `author_not_writer`, as the reader does). `Resigner.hint`: `{"next": REPAIR}` for a record
  this rule would re-sign, nothing for any other (a foreign or revoked author is not repaired by the rotation).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast

from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_decode, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import revoked_agents

REPAIR = "agent-platform credentials rotate --force"
"""What re-signs a record a replaced agent of the user wrote last (`next` of such an `unverifiable` record)."""
SKEW = timedelta(seconds=300)
"""The margin between the clocks of two signers whose signed times are compared (also `credkey.SKEW`)."""


def left(error: PlatformError) -> bool:
    """A record the re-seal after a rotation leaves as it is: gone (`not_found`) or not opening with the re-signer's
    rule (`hub_refused` with a `reason`, `account.unverified`). A refusal of the hub itself (`hub_error`) is not: the
    step fails and runs again (`credkey._further`)."""
    return error.code == "not_found" or (error.code == "hub_refused" and "hub_error" not in error.fields)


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
    replaced_at: dict[str, datetime] = {}
    revoked_at: dict[str, datetime] = {}
    keys: dict[str, str] = {}

    def earliest(times: dict[str, datetime], agent: str, at: datetime) -> None:
        times[agent] = min(at, times.get(agent, at))

    for log in logs:
        agents = [p for p in log.state.principals.values() if p.parent == user]
        for agent in agents:
            keys[agent.id] = agent.sig
            if agent.removed_seq is None:
                continue
            at = parse_time(cast(dict[str, Any], log.entries[agent.removed_seq]["body"])["ts"])
            earliest(ended, agent.id, at)
            if agent.removed_by_owner:
                earliest(revoked_at, agent.id, at)
            # one entry per `seq`: an agent that joined at the removal's `seq` replaced it there (a `remove` adds none)
            for other in agents:
                if other.joined_seq == agent.removed_seq and cast(int, other.gen) > cast(int, agent.gen):
                    successor[agent.id] = other.id
                    earliest(replaced_at, agent.id, at)
    found: dict[str, Replaced] = {}
    for replaced, follows in successor.items():
        last = follows
        while last in successor:  # generations only grow along the chain: it ends
            last = successor[last]
        # its owner revoked it before any replacement: a revocation, whatever a stale entry of another log says
        first_revoked = revoked_at.get(replaced)
        if last not in revoked and (first_revoked is None or first_revoked > replaced_at[replaced]):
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
        return found.key if signed <= found.ended + SKEW else None

    def hint(self, record: object) -> dict[str, str]:
        """`{"next": REPAIR}` when this rule re-signs the record (module docstring), else nothing."""
        header = record.get("header") if isinstance(record, dict) else None
        if not isinstance(header, dict) or self.key(header.get("author"), header.get("ts")) is None:
            return {}
        return {"next": REPAIR}
