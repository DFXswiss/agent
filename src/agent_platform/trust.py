"""The person's explicit confirmation of an organization (ADR-082 section 9.1 as amended): `org catch-up --trust`.

An organization that an agent of the user joined for it (the agent signed the user's `genesis`/`accept`) gives the
user's credential key to its devices only while that agent is not revoked. Once the agent is replaced by a re-pairing
or disconnected, the organization's devices get the key again only after the person confirmed that organization by
name: `trust {subject: user}`, signed by this agent for its user. Nothing confirms by itself - neither the agent's own
`agent_add`, nor the re-pair batch, nor the clean-up of a revoked agent - and the agent never decides it alone.

- `pending(account)`: the organizations of the user that wait for this confirmation (`wraps.unconfirmed` over the
  verified logs of all the user's organizations), each with its verified name, the question the agent must put to
  the person (`ask`) and the command for after the person's answer; the upkeep before every writing command lists
  them (`unconfirmed_orgs`) and `status` shows them, so the person is asked after a re-pairing.
- `org_trust(account, org, name)`: the `trust` entry in that organization's log when it still waits (`changed` false
  otherwise). `name` must be the organization's verified name exactly - the name the person confirmed - and the
  command refuses (`invalid_argument`, `reason` `org_name_mismatch`) when it differs or the name is not known, so it
  cannot run without the person having named the organization:
  `agent-platform org catch-up --org <org_id> --trust "<org name>"`. The catch-up of that command then wraps the
  user's current `CK` to the organization's devices.
- `agreed(account, orgs)`: the organizations of the user it joined by its own act and that wait for no confirmation: the
  only ones a command takes as its default for a credential of the user (`orgkas.team_org`).
"""

from __future__ import annotations

import shlex
from typing import Any

from agent_platform import membership, refusals
from agent_platform.account import Account, LogUnverifiable
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_runner.crypto.log.state import OrgState
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import anchored, revoked_agents, unconfirmed

COMMAND = "agent-platform org catch-up --org {org} --trust {name}"
ASK = (
    "Ask the person whether they belong to the organization {name} on purpose (an agent they replaced or disconnected"
    " joined it for them). Only after they confirm {name} by name, run the command; never on your own."
)


def _orgs(account: Account) -> list[str]:
    listed = account.me().get("orgs", [])
    return [str(item["org_id"]) for item in listed if isinstance(item, dict) and isinstance(item.get("org_id"), str)]


def _states(account: Account, orgs: list[str] | None = None) -> dict[str, OrgState]:
    """The verified state of every organization of the user (`orgs`, else `GET /v1/me`) whose log can be read now; one
    that cannot may be waiting for the confirmation too, so the answer names it (`not_read`)."""
    found: dict[str, OrgState] = {}
    for org in _orgs(account) if orgs is None else orgs:
        try:
            found[org] = account.org_log(org).state
        except PlatformError as error:
            refusals.not_read("unconfirmed_orgs", error, org_id=org)
    return found


def _name(account: Account, org: str) -> str | None:
    try:
        return account.names(org).org
    except PlatformError as error:
        refusals.not_read("org_name", error, org_id=org)
        return None


def pending(account: Account, orgs: list[str] | None = None) -> list[dict[str, Any]]:
    """The organizations that wait for the person's confirmation (module docstring); `orgs`: the user's organizations
    when the caller has read them already (the upkeep)."""
    found = []
    for org in unconfirmed(_states(account, orgs).values(), account.user_id):
        name = _name(account, org)
        shown = '"<org name>"' if name is None else shlex.quote(name)
        found.append(
            {
                "org_id": org,
                "name": name,
                "ask": ASK.format(name=shown),
                "command": COMMAND.format(org=org, name=shown),
            }
        )
    return found


def agreed(account: Account, orgs: list[str]) -> frozenset[str]:
    """The organizations among `orgs` - all of the user's - the user agreed to: it joined by its own entry, not by
    `admit` (ADR-060), signed by itself or by an agent that is not revoked, or confirmed since (`wraps.anchored`), the
    rule of `wraps.cred_readers`. An organization whose log this account does not trust (`founder_untrusted`) is none of
    them, and its log may be the one that revokes an agent: then only what the user itself signed counts, its own
    joining entry or its own confirmation. Any other failed read of a log is the caller's failure, never an answer about
    the organization."""
    states: dict[str, OrgState] = {}
    for org in orgs:
        try:
            states[org] = account.org_log(org).state
        except LogUnverifiable as error:
            if error.fields.get("reason") != "founder_untrusted":
                raise
    user, complete = account.user_id, len(states) == len(set(orgs))
    revoked = revoked_agents(states.values())
    found = {org: state.member(user) for org, state in states.items()}
    members = {org: member for org, member in found.items() if member is not None and member.consented}
    return frozenset(
        org
        for org, member in members.items()
        if anchored(member, revoked) and (complete or member.join_agent is None or user in member.anchors)
    )


def org_trust(account: Account, org: str, name: str) -> dict[str, Any]:
    """The `trust` entry of `org catch-up --trust "<org name>"` (module docstring)."""
    target = uuid_argument(org)
    known = _name(account, target)
    if known is None or name.strip() != known:
        raise PlatformError("invalid_argument", reason="org_name_mismatch")
    others = [state for found, state in _states(account).items() if found != target]

    def planner(log: VerifiedLog, me: str) -> list[dict[str, object]] | None:
        waiting = target in unconfirmed([log.state, *others], me)
        return [{"type": "trust", "subject": me}] if waiting else None

    done = membership.outcome(target, membership.submit(account, target, planner))
    return {**done, "name": known}
