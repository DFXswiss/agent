"""Real revocation of an agent (ADR-082 sections 4 and 9; twin of the web client's revocation and its background
clean-up).

A user may have any number of agents (ADR-432); a revocation ends exactly the agents it names, never the others.

- `agents revoke --id <agent>` of another agent of the user (any of its orchestrators, `agents list`): the hub
  refuses its key at once (`DELETE /v1/me/agents/{id}`), then the agent is removed from every log of the user in which
  it is still active (`remove{subject: agent}` with the rotation of its R and the wraps of the new epochs for every
  remaining reader, the user's other agents included, `membership.submit`), then the user's `CK` is rotated and the
  user's records are re-encrypted (`credkey.rotate_if_owed`: the agent was a credential reader and lost it). Nothing
  new is wrapped to its key.
- `agents revoke --id <this agent>`: an agent with its own identity first leaves every log in which it is active
  (`remove{subject: self, by: self}`: its R becomes `pending` and is rotated by its user's other clients or the
  admins, as for a member that leaves), then the hub revokes it and the tool deletes its state, journaled first in
  `replacements.jsonl` like a state revoked at the hub (`Home.revoked_state`, ADR-082 section 9.14), so a pairing
  started with `--replace --reason` before still names its reason.
- `agents revoke --all`: the other agents as above, then this agent as above, then `DELETE /v1/me/agents`.
- `cleanup`, an upkeep step before every writing command (`upkeep.prepare`): every agent of the user other than this
  one that is still active in a verified log but revoked - removed in any verified log, or superseded there by an
  agent added without `alongside` (an entry of before ADR-432)
  (`revoked_agents`), or revoked at the hub (`GET /v1/me/agents`, read only when such an agent exists) - is removed
  from that log with its R, as the browser's background job does.

An account that holds the user's identity (mode "user") is no principal of the logs: revoking itself only revokes it
at the hub.

While the hub decides these steps by the person's step confirmation (ADR-1750 gap G1: the switch `step_confirmation`
is on and the account has a passkey, `_person_confirms`), nothing is written before the person decided: the gated
`DELETE` goes first and waits for the decision (`AgentClient.call`), so a decline or an expiry ends the command before
any log entry or key rotation. A revocation of this agent (`--all` or its own `--id`) then cannot leave the logs itself,
because its key is revoked: the user's other clients and the web client's background clean-up remove it and the other
revoked agents and rotate what is owed (`cleanup`, `credkey.rotate_if_owed`), as for every agent revoked at the hub.
Without the confirmation, an agent in a session (`relay`) is refused the revocation of itself (`not_in_session`)
before anything is written, since the hub refuses its `DELETE` to an agent paired to a session.
"""

from __future__ import annotations

from typing import Any

from agent_platform import credkey, membership, refusals, relay
from agent_platform.account import OWN, Account
from agent_platform.errors import LEFT_TO_OTHERS, PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.state import SELF_REVOKED_REASON
from agent_runner.crypto.log.state import AGENT
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import revoked_agents

REVOKED = "revoked"
CONFIG = "/v1/config"
STEP_CONFIRMATION = "step_confirmation"


def _person_confirms(account: Account) -> bool:
    """Whether the hub decides this account's revocations by the person's step confirmation (module docstring)."""
    features = account.call("GET", CONFIG).get("features")
    if not isinstance(features, dict) or features.get(STEP_CONFIRMATION) is not True:
        return False
    passkeys = account.me().get("passkeys")
    return isinstance(passkeys, list) and len(passkeys) > 0


def _logs(account: Account, step: str | None = None) -> list[VerifiedLog]:
    """The verified logs of the user's orgs. One that cannot be read (or the list itself) is left out: for `agents
    revoke` that org keeps the agent, so it is named in `refused` as `step`; the upkeep (None) names it by its own steps
    and cleans up at the next run."""

    def left_out(error: PlatformError, **where: object) -> None:
        if step is not None:
            refusals.refuse(step, error, **where)

    try:
        listed = account.me().get("orgs", [])
    except PlatformError as error:
        left_out(error)
        return []
    found = []
    for item in listed:
        org = item.get("org_id") if isinstance(item, dict) else None
        if not isinstance(org, str):
            continue  # no organization
        try:
            found.append(account.org_log(org))
        except PlatformError as error:
            left_out(error, org_id=org)
    return found


def _others(account: Account, logs: list[VerifiedLog]) -> dict[str, list[str]]:
    """Org -> the user's agents other than this one that are active in its verified log."""
    found: dict[str, list[str]] = {}
    for log in logs:
        for principal in log.state.principals.values():
            mine = principal.kind == AGENT and principal.parent == account.user_id and principal.active
            if mine and principal.id != account.agent_id:
                found.setdefault(log.state.org, []).append(principal.id)
    return found


def _hub_revoked(account: Account) -> set[str]:
    rows = rows_of(account.call("GET", "/v1/me/agents"), "agents")
    return {
        str(row["agent_id"]) for row in rows if row.get("state") == REVOKED and isinstance(row.get("agent_id"), str)
    }


def remove(account: Account, org: str, agent: str) -> dict[str, Any]:
    """`remove{subject: agent}` in `org` while it is active there (R rotated in the batch unless it leaves)."""

    def planner(log: VerifiedLog, me: str) -> list[dict[str, object]] | None:
        found = log.state.member(agent)
        return None if found is None else [{"type": "remove", "subject": agent}]

    return membership.outcome(org, membership.submit(account, org, planner))


def cleanup(account: Account, only: set[str] | None = None) -> list[dict[str, Any]]:
    """Remove revoked agents of the user from every log where they are still active (module docstring); `only`
    names agents revoked anyway (no question to the hub). Without `only` a refusal ends the step (the upkeep names it);
    with it every org is tried and a refused one is named in `refused`."""
    logs = _logs(account, None if only is None else "remove_agent")
    others = _others(account, logs)
    if not others:
        return []
    revoked = set(revoked_agents(log.state for log in logs)) | (only or set())
    if any(agent not in revoked for agents in others.values() for agent in agents):
        revoked |= _hub_revoked(account)
    removed = []
    for org, agents in sorted(others.items()):
        for agent in agents:
            if agent not in revoked:
                continue
            try:
                removed.append({**remove(account, org, agent), "agent_id": agent})
            except PlatformError as error:
                if only is None:
                    raise
                refusals.refuse("remove_agent", error, org_id=org, agent_id=agent)
    return removed


def _leave(account: Account) -> list[dict[str, Any]]:
    """This agent leaves every log in which it is active (its R becomes pending)."""
    if account.mode != OWN:
        return []
    return [
        remove(account, log.state.org, account.agent_id)
        for log in _logs(account, "leave")
        if log.state.member(account.agent_id) is not None
    ]


def _revoke_confirmed(account: Account, every: bool) -> dict[str, Any]:
    """The revocation of this agent (and with `every` of all agents of the user) the person confirms: the gated
    `DELETE` first, nothing written before it (module docstring). The revoked key cannot leave the logs afterwards, so
    `left` names each org whose log still holds a revoked agent, with who removes it (`next`): that is the design of
    this path, not a refusal; an org whose log could not be read is one (`refused`)."""
    logs = _logs(account, "leave")
    active = _others(account, logs) if every else {}
    if account.mode == OWN:
        for log in logs:
            if log.state.member(account.agent_id) is not None:
                active.setdefault(log.state.org, []).append(account.agent_id)
    left = [{"org_id": org, "agents": agents, "next": LEFT_TO_OTHERS} for org, agents in sorted(active.items())]
    result: dict[str, Any]
    if every:
        count = account.call("DELETE", "/v1/me/agents").get("revoked")
        result = {"revoked": count if isinstance(count, int) else None}
    else:
        account.call("DELETE", f"/v1/me/agents/{segment(account.agent_id)}")
        result = {"revoked": 1, "agent_id": account.agent_id}
    account.home.revoked_state(account.state, SELF_REVOKED_REASON)
    return {**result, "removed": [], "left": left, "cleanup": "other_clients", "this_agent_revoked": True}


def agents_revoke(account: Account, agent: str | None, every: bool) -> dict[str, Any]:
    """`agents revoke --id|--all` (module docstring)."""
    if every == (agent is not None):
        raise PlatformError("invalid_argument")
    itself = every or agent == account.agent_id
    if itself:  # the deletion of this state owes a journal line: check it before any step at the hub
        account.home.check_journal()
        if _person_confirms(account):
            return _revoke_confirmed(account, every)
        if relay.relay_path() is not None:
            raise PlatformError("not_in_session")
    result: dict[str, Any] = {}
    if agent is not None and not itself:
        target = uuid_argument(agent)
        account.call("DELETE", f"/v1/me/agents/{segment(target)}")
        result = {"revoked": 1, "agent_id": target, "removed": cleanup(account, {target})}
    if every:
        result = {
            "removed": cleanup(account, {a for found in _others(account, _logs(account)).values() for a in found})
        }
    if result.get("removed"):
        result["credentials"] = membership.follow_up("credentials", lambda: credkey.rotate_if_owed(account))
    if not itself:
        return {**result, "this_agent_revoked": False}
    left = _leave(account)
    if every:
        answer = account.call("DELETE", "/v1/me/agents")
        count = answer.get("revoked")
        result["revoked"] = count if isinstance(count, int) else None
    else:
        account.call("DELETE", f"/v1/me/agents/{segment(account.agent_id)}")
        result.update(revoked=1, agent_id=account.agent_id)
    account.home.revoked_state(account.state, SELF_REVOKED_REASON)
    return {**result, "left": left, "this_agent_revoked": True}
