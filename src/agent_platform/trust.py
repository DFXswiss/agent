"""The person's explicit confirmation of an organization (ADR-082 section 9.1 as amended): `org catch-up --trust`.

An organization that an agent of the user joined for it (the agent signed the user's `genesis`/`accept`) gives the
user's credential key to its devices only while that agent is not revoked. Once the agent is replaced by a re-pairing
or disconnected, the organization's devices get the key again only after the person confirmed that organization by
name: `trust {subject: user}`, signed by this agent for its user. Nothing confirms by itself - neither the agent's own
`agent_add`, nor the re-pair batch, nor the clean-up of a revoked agent.

- `pending(account)`: the organizations of the user that wait for this confirmation (`wraps.unconfirmed` over the
  verified logs of all the user's organizations), each with its name and the command; the upkeep before every writing
  command lists them (`unconfirmed_orgs`) and `status` shows them, so the person is asked after a re-pairing.
- `org_trust(account, org)`: the `trust` entry in that organization's log when it still waits (`changed` false
  otherwise). The person runs `agent-platform org catch-up --org <org_id> --trust`, or approves it when an agent asks;
  the catch-up of that command then wraps the user's current `CK` to the organization's devices.
"""

from __future__ import annotations

from typing import Any

from agent_platform import membership
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_runner.crypto.log.state import OrgState
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import unconfirmed

COMMAND = "agent-platform org catch-up --org {org} --trust"


def _orgs(account: Account) -> list[str]:
    listed = account.me().get("orgs", [])
    return [str(item["org_id"]) for item in listed if isinstance(item, dict) and isinstance(item.get("org_id"), str)]


def _states(account: Account, orgs: list[str] | None = None) -> dict[str, OrgState]:
    """The verified state of every organization of the user (`orgs`, else `GET /v1/me`) whose log can be read now."""
    found: dict[str, OrgState] = {}
    for org in _orgs(account) if orgs is None else orgs:
        try:
            found[org] = account.org_log(org).state
        except (PlatformError, KeyError, TypeError):
            continue
    return found


def _name(account: Account, org: str) -> str | None:
    try:
        return account.names(org).org
    except PlatformError:
        return None


def pending(account: Account, orgs: list[str] | None = None) -> list[dict[str, Any]]:
    """The organizations that wait for the person's confirmation (module docstring); `orgs`: the user's organizations
    when the caller has read them already (the upkeep)."""
    states = _states(account, orgs)
    return [
        {"org_id": org, "name": _name(account, org), "command": COMMAND.format(org=org)}
        for org in unconfirmed(states.values(), account.user_id)
    ]


def org_trust(account: Account, org: str) -> dict[str, Any]:
    """The `trust` entry of `org catch-up --trust` (module docstring)."""
    target = uuid_argument(org)
    others = [state for found, state in _states(account).items() if found != target]

    def planner(log: VerifiedLog, me: str) -> list[dict[str, object]] | None:
        waiting = target in unconfirmed([log.state, *others], me)
        return [{"type": "trust", "subject": me}] if waiting else None

    done = membership.outcome(target, membership.submit(account, target, planner))
    return {**done, "name": _name(account, target)}
