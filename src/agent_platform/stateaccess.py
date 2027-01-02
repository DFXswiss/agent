"""`agents access --id <agent_id>`: the agent that holds the account's identity states the full access of the account's
other agents (ADR-5003 section 9; 11-agent-access.md section 8.4).

The kind of access of an agent stands in the logs as `agent_access {subject, access}`, signed by the user's own key
(ADR-4880). In an account without a passkey the agent that registered or recovered it holds that key (ADR-082 section
7), so it writes the entry: for a local agent with a key of its own whose certificate names no kind, and for the hosted
orchestrator.

- Every agent is named by its ID (`--id`, repeatable, at most `MAX_AGENTS`); nothing states all agents at once.
- For every organization of the account whose verified log holds a named agent as an active agent of this user without
  full access, one batch with one `agent_access {subject, access: full}` per such agent goes through
  `POST /v1/orgs/{org}/log` (`membership.submit`), signed by the identity. The hub decides again: it takes the entry
  only from the agent that holds the identity, and only for an active agent of the same user that is a local agent or
  the hosted orchestrator (`agent_hub.agents.statement`).
- The result names, per agent, the organizations in which the statement was written (`stated`) and those whose log
  named it with full access already (`already`). An agent no log names as an active agent of this user is `missing`:
  nothing was written for it, and the command does not answer success (`refused`, step `agent_access`). So does an
  organization whose log could not be read or whose hub refused the batch, named with the error as it came.
- Only logs that were read say that an agent is `missing`. An organization whose log was not read - the hub did not
  answer, or refused the read - is named in `unread`, and an agent found in no other log is then not `missing`: the
  command does not know it, and says so with the error of that organization (`hub_unreachable`, `hub_timeout`), never
  with `not_found`.

An agent that signs with a key of its own holds no identity and writes nothing (`not_own_account`, reason
`identity_not_held`).

The statement is made once. `carry`, an upkeep step before every writing command of the agent that holds the identity,
states it in a log that names the agent without a kind while another log of the account states its full access: an
organization founded or joined later needs no second run of the command (ADR-4749 group C).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from agent_platform import membership, refusals
from agent_platform.account import Account
from agent_platform.batch import Built
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_runner.crypto.agent import ACCESS_FULL
from agent_runner.crypto.log.state import AGENT
from agent_runner.crypto.log.verify import VerifiedLog

STEP = "agent_access"
MAX_AGENTS = 16
"""The most agents one run names (the hub's `agents.statement.MAX_SUBJECTS` of one batch)."""


def _named(log: VerifiedLog, me: str, agents: Sequence[str]) -> dict[str, bool]:
    """The named agents that are active agents of `me` in `log`, each with whether the log names its full access."""
    found = {}
    for agent in agents:
        principal = log.state.principals.get(agent)
        if principal is not None and principal.kind == AGENT and principal.parent == me and principal.active:
            found[agent] = principal.access == ACCESS_FULL
    return found


def _plan(agents: Sequence[str]) -> membership.Planner:
    def plan(log: VerifiedLog, me: str) -> membership.Fields | None:
        owed = [agent for agent, full in _named(log, me, agents).items() if not full]
        return [{"type": STEP, "subject": agent, "access": ACCESS_FULL} for agent in owed] or None

    return plan


def _orgs(account: Account) -> list[str]:
    listed = [item.get("org_id") for item in account.me().get("orgs", []) if isinstance(item, dict)]
    return sorted(org for org in listed if isinstance(org, str))


def _written(built: Built | None) -> set[str]:
    """The agents whose statement the sent batch holds."""
    bodies = [] if built is None else [cast(dict[str, object], entry["body"]) for entry in built.entries]
    return {str(body["subject"]) for body in bodies if body["type"] == STEP}


def state_full(account: Account, agents: Sequence[str]) -> dict[str, Any]:
    """`agents access` (module docstring)."""
    named = list(dict.fromkeys(uuid_argument(agent) for agent in agents))
    if not named or len(named) > MAX_AGENTS or account.agent_id in named:
        raise PlatformError("invalid_argument")
    if account.identity is None:
        raise PlatformError("not_own_account", reason="identity_not_held")
    stated: dict[str, list[str]] = {agent: [] for agent in named}
    already: dict[str, list[str]] = {agent: [] for agent in named}
    seen: set[str] = set()
    unread: list[str] = []
    for org in _orgs(account):
        try:
            before = _named(account.org_log(org), account.user_id, named)
        except PlatformError as error:
            refusals.refuse(STEP, error, org_id=org)
            unread.append(org)
            continue
        seen.update(before)
        try:
            built = None if all(before.values()) else membership.submit(account, org, _plan(named))
        except PlatformError as error:
            refusals.refuse(STEP, error, org_id=org)
            continue
        written = _written(built)
        for agent in sorted(written):
            stated[agent].append(org)
        for agent, full in before.items():
            if full and agent not in written:
                already[agent].append(org)
    rows = []
    for agent in named:
        # only logs that were read say that an agent stands in none: a log that was not read says nothing about it
        missing = agent not in seen and not unread
        if missing:
            refusals.refuse(STEP, PlatformError("not_found"), agent_id=agent)
        rows.append({"agent_id": agent, "stated": stated[agent], "already": already[agent], "missing": missing})
    return {"access": ACCESS_FULL, "agents": rows, "unread": unread}


def _carried(logs: dict[str, VerifiedLog], me: str) -> dict[str, list[str]]:
    """Per organization, the active agents of `me` its log names without a kind of access while another log of `logs`
    states their full access; none that any of the logs removed."""
    full: set[str] = set()
    gone: set[str] = set()
    for log in logs.values():
        for principal in log.state.principals.values():
            if principal.kind != AGENT or principal.parent != me:
                continue
            if not principal.active:
                gone.add(principal.id)
            elif principal.access == ACCESS_FULL:
                full.add(principal.id)
    owed: dict[str, list[str]] = {}
    for org, log in logs.items():
        here = [p.id for p in log.state.principals.values() if p.kind == AGENT and p.parent == me and p.active]
        named = sorted(agent for agent in here if agent in full - gone and log.state.principals[agent].access is None)
        if named:
            owed[org] = named[:MAX_AGENTS]
    return owed


def _follow(agents: Sequence[str]) -> membership.Planner:
    """The statement for those of `agents` the log still names as active agents of the user without a kind."""

    def plan(log: VerifiedLog, me: str) -> membership.Fields | None:
        owed = [agent for agent in _named(log, me, agents) if log.state.principals[agent].access is None]
        return [{"type": STEP, "subject": agent, "access": ACCESS_FULL} for agent in owed] or None

    return plan


def carry(account: Account, orgs: Sequence[str]) -> tuple[list[dict[str, Any]], list[tuple[str, PlatformError]]]:
    """An upkeep step of the agent that holds the account's identity (`upkeep.prepare`): the full access one log of the
    account states for an agent is stated in every other log that names the agent without a kind - an organization
    the account founded or joined since, into which the agent added itself. The statement was made once (`agents
    access`, or the confirmation that connected the agent); this writes no new one, it only follows the agent into the
    log. `orgs` are the organizations of the account. Returns what was written (`{org_id, agents}`) and the refusals
    per organization. An agent with a key of its own writes nothing: the entry is the user's key's alone."""
    if account.identity is None:
        return [], []
    done: list[dict[str, Any]] = []
    failed: list[tuple[str, PlatformError]] = []
    logs: dict[str, VerifiedLog] = {}
    for org in sorted(orgs):
        try:
            logs[org] = account.org_log(org)
        except PlatformError as error:
            failed.append((org, error))
    for org, agents in _carried(logs, account.user_id).items():
        try:
            built = membership.submit(account, org, _follow(agents))
        except PlatformError as error:
            if error.fields.get("hub_error") == "forbidden":
                # the hub takes the entry from this agent only in an account without a passkey (`agents.statement`);
                # in one with a passkey the person's own client states it, so nothing of this command is missing
                refusals.settled(error)
                continue
            failed.append((org, error))
            continue
        written = sorted(_written(built))
        if written:
            done.append({"org_id": org, "agents": written})
    return done, failed


def _access(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return state_full(account, args.id)


def register(tree: Tree) -> None:
    group = tree.group("agents", "your connected AI agents and the main agents of tasks")
    sub = tree.command(
        group,
        "access",
        _access,
        "state the full access of other agents of this account, each named by --id (only the agent that holds the"
        " account's identity)",
        example="agent-platform agents access --id <agent_id>",
        words="vollzugriff agent erklären zugriff festhalten full access state agent kind of access",
        then="agent-platform agents list",
    )
    sub.add_argument("--id", action="append", required=True, help="agent_id of `agents list`; repeat for several")
