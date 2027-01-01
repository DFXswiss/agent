"""Records of a replaced agent, re-signed by its successor (ADR-082 sections 9.5 and 9.14).

Readers accept a record whose author is the owner, the owner's active, not revoked agent or a device the verified logs
entitle to the owner's `CK` - nothing else (ADR-082 section 9.5). When a new pairing replaces the user's agent, the
records the old agent wrote stop verifying; the user's client re-signs them with the rotation of `CK` that the
replacement owes. The primary records follow the rotation's own rule of section 9.5 (`credkey._author_key`: the
records of every former agent of the user are re-signed, those of a device that lost eligibility dropped, and so are
those under an epoch only a former agent wrapped above the bound of section 9.15, `Account.cred_split`). The
further records - which section 9.5 did not reach - follow right after it (`identities.rewrap_own`,
`subscriptions.resign_replaced`, `mailboxes.resign_replaced`), and only under this narrower rule, so that nothing is
widened for an agent the person revoked (section 9.14). A record already affected before this was built is repaired by
the next writing command of the updated tool (`credkey.follow_replacements`), or at once by the same step on demand,
`REPAIR` (`credentials rotate --force`, which only the user's own clients may run).

- `replaced_agents`: an agent of the user that an `agent_add` (or the `agent` member of `genesis`/`accept`) of a higher
  generation of the same user removed at the same `seq` in a verified log of the user's orgs (`verify._add_agent`), and
  that no removal by its owner (`removed_by_owner`: "Disconnect" or `agents revoke` once their clean-up landed, the
  agent leaving by itself) ended before that replacement in any log - a `remove` has no successor at its `seq`, and a
  clean-up removal after the replacement (a stale entry of another log) does not count against it. A removal with its
  user (the user left one org) or by an admin is no revocation and does not end its history. Every chain of
  successors - one per log that replaced it, so the order of the logs never matters - must end at an agent
  `revoked_agents` does not name, or at one the hub revoked only because its orchestrator session ended
  (`revoked_reason` `session_ended`: the end of a `pair --session` agent is no decision of the person about it, a
  "Disconnect" is). The agent's history ends at the signed `ts` of the earliest entry that replaced it.
- `Resigner.replaced`: judged only over the logs of every org of the user (`Account.all_user_logs`): a log the hub
  holds back could hide the revocation of the agent, so then nobody counts. Of those, the agents that the hub also
  lists as revoked for being replaced, or because their orchestrator session ended - no decision of the person, and the
  logs show the replacement that followed (`hub_revoked`, `GET /v1/me/agents`, `revoked_reason` `replaced` or
  `session_ended`, as `revoke.cleanup` reads the hub's revocations; one request, only when needed): a "Disconnect"
  revokes at the hub first and in the logs afterwards, and a clean-up that has not landed yet must not make the
  disconnected agent look replaced. The hub can only narrow this (no answer: nobody). The automatic steps (`credkey`)
  and the person's own `credentials rotate` use the same rule, also for an agent a pairing on another computer
  replaced: no record is left "not verifiable" (decision B of 2026-12-02, "never orphan").
- `Resigner.key`: the signing key of such an agent for a record whose signed header `ts` is not later than that end,
  with the clock margin `SKEW` between the two signers, and whose header epoch has a wrap to the actor by the user, the
  actor or an active agent of the user (`Account.vouched_epochs`, ADR-082 section 9.15: an epoch only a former agent
  wrapped is never re-signed under, also once a later rotation of any client raised the bound above it); None for
  anybody else (the caller answers `author_not_writer`, as the reader does). The replaced agent signs `ts` itself,
  so the bound only leaves out what an honest agent cannot have written (the hub refuses a revoked agent's key); it
  is no barrier against whoever holds that key together with a hub that stores what it writes. That residual risk -
  an old key that still exists, for example on the computer a pairing elsewhere replaced, and a colluding hub - is
  accepted (ADR-082 section 9.14). The `ts` of a subscription is not compared (`time_of`): it may be the one of the
  version it replaced (`sublist.signed_at`), signed by a clock that ran ahead, so it says nothing about when this
  agent wrote, and the bound would lose the login. `Resigner.hint`: `{"next": REPAIR}` for a record this rule would
  re-sign, nothing for any other (a foreign or revoked author is not repaired by the rotation).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast

from agent_platform import refusals
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_runner.crypto.encoding import b64u_decode, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import revoked_agents
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS

REPAIR = "agent-platform credentials rotate --force"
"""What re-signs a record a replaced agent of the user wrote last (`next` of such an `unverifiable` record)."""
SKEW = timedelta(seconds=300)
"""The margin between the clocks of two signers whose signed times are compared (also `credkey.SKEW`)."""
CARRIED = object()
"""The time of a record whose `ts` need not be its author's own (`time_of`)."""


def time_of(header: Mapping[str, Any]) -> object:
    """The time `Resigner.key` compares for the record of `header`: its `ts`, `CARRIED` for a subscription (module
    docstring)."""
    return CARRIED if str(header.get("kind")) in SUBSCRIPTION_KINDS else header.get("ts")


def left(error: PlatformError) -> bool:
    """A record the re-seal after a rotation leaves as it is: gone (`not_found`) or not opening with the re-signer's
    rule (`hub_refused` with a `reason`, `account.unverified`). A refusal of the hub itself (`hub_error`) is not: the
    step fails and runs again (`credkey._further`)."""
    return error.code == "not_found" or (error.code == "hub_refused" and "hub_error" not in error.fields)


def named(error: PlatformError) -> bool:
    """Whether a record that is `left` misses its re-seal, so the command names it. One that is gone needs none, and one
    whose author the re-signer's rule does not cover (`author_not_writer`: revoked or foreign) is no part of the step:
    it stays unverifiable by design, and the list shows it so without a repair (ADR-082 section 9.14)."""
    return error.code != "not_found" and error.fields.get("reason") != "author_not_writer"


@dataclass(frozen=True)
class Replaced:
    """An agent its own replacement chain superseded: its signing key and the end of its history (its replacement)."""

    key: bytes
    ended: datetime


def replaced_agents(
    logs: Sequence[VerifiedLog], user: str, session_ended: Callable[[], frozenset[str]] = frozenset
) -> dict[str, Replaced]:
    """Agent ID -> `Replaced` for every agent of `user` replaced by its successor in the user's own chain (module
    docstring). `session_ended`: the agents the hub revoked only because their orchestrator session ended (asked only
    when a chain ends at a revoked agent)."""
    revoked = revoked_agents([log.state for log in logs])
    successors: dict[str, set[str]] = {}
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
            if agent.removed_by_owner:
                earliest(revoked_at, agent.id, at)
            # one entry per `seq`: an agent that joined at the removal's `seq` replaced it there (a `remove` adds none)
            for other in agents:
                if other.joined_seq == agent.removed_seq and cast(int, other.gen) > cast(int, agent.gen):
                    successors.setdefault(agent.id, set()).add(other.id)
                    earliest(replaced_at, agent.id, at)

    def ends_active(agent: str) -> bool:
        # every way along the successors - one per log that replaced it - must end at an agent that is not revoked, or
        # that the hub revoked only because its orchestrator session ended (the end of a `pair --session` agent is no
        # decision of the person about it), whatever order the logs come in; generations only grow along a way
        follows = successors.get(agent)
        if follows is None:
            return agent not in revoked or agent in session_ended()
        return all(ends_active(other) for other in follows)

    found: dict[str, Replaced] = {}
    for replaced, follows in successors.items():
        # its owner revoked it before any replacement: a revocation, whatever a stale entry of another log says
        first_revoked = revoked_at.get(replaced)
        chain = all(ends_active(other) for other in follows)
        if chain and (first_revoked is None or first_revoked > replaced_at[replaced]):
            found[replaced] = Replaced(b64u_decode(keys[replaced], 32), replaced_at[replaced])
    return found


def hub_revoked(account: Account) -> dict[str, str]:
    """The user's agents the hub revoked, with the reason (`GET /v1/me/agents`); none when it does not answer, which
    `not_read` names: the records of a replaced agent may then stay signed by it."""
    try:
        rows = rows_of(account.call("GET", "/v1/me/agents"), "agents")
    except PlatformError as error:
        refusals.not_read("revoked_agents", error)
        return {}
    return {
        str(row["agent_id"]): str(row.get("revoked_reason"))
        for row in rows
        if row.get("state") == "revoked" and isinstance(row.get("agent_id"), str)
    }


@dataclass
class Resigner:
    """The keys of replaced agents of the account's user whose records the actor re-signs (module docstring); the logs
    and the hub are read once, on first use."""

    account: Account
    _found: dict[str, Replaced] | None = field(default=None, repr=False)
    _logs: list[VerifiedLog] = field(default_factory=list, repr=False)
    _vouched: set[int] | None = field(default=None, repr=False)

    def replaced(self) -> dict[str, Replaced]:
        if self._found is None:
            # a log the hub holds back could hide a revocation: no verdict without every log of the user's orgs
            logs = self.account.all_user_logs()
            asked: list[dict[str, str]] = []

            def revocations() -> dict[str, str]:  # the hub is asked once, and only when needed
                if not asked:
                    asked.append(hub_revoked(self.account))
                return asked[0]

            def ended() -> frozenset[str]:
                return frozenset(agent for agent, why in revocations().items() if why == "session_ended")

            found = {} if logs is None else replaced_agents(logs, self.account.user_id, ended)
            # replaced, or ended with its orchestrator session (no decision of the person) and then replaced in the logs
            settled = ("replaced", "session_ended")
            replaced = {agent for agent, why in revocations().items() if why in settled} if found else set()
            self._found = {agent: item for agent, item in found.items() if agent in replaced}
            self._logs = [] if logs is None else list(logs)
        return self._found

    def vouched(self) -> set[int]:
        """The epochs a re-signed record may be under (module docstring), judged over the logs `replaced` read."""
        if self._vouched is None:
            self.replaced()
            self._vouched = self.account.vouched_epochs(self._logs)
        return self._vouched

    def key(self, author: object, ts: object, epoch: object) -> bytes | None:
        """The signing key of a replaced agent for a record it signed at `ts` (`time_of`) within its history under a
        vouched `epoch`; None otherwise."""
        found = self.replaced().get(author) if isinstance(author, str) else None
        if found is None or not isinstance(epoch, int) or isinstance(epoch, bool) or epoch not in self.vouched():
            return None
        if ts is CARRIED:
            return found.key
        try:
            signed = parse_time(ts)
        except CryptoError:
            return None
        return found.key if signed <= found.ended + SKEW else None

    def hint(self, record: object) -> dict[str, str]:
        """`{"next": REPAIR}` when this rule re-signs the record (module docstring), else nothing."""
        header = record.get("header") if isinstance(record, dict) else None
        if not isinstance(header, dict) or self.key(header.get("author"), time_of(header), header.get("epoch")) is None:
            return {}
        return {"next": REPAIR}
