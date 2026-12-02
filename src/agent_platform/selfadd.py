"""The agent adds itself where its user is and it is missing (ADR-082 sections 1 and 9.1; owner rule E-04), an upkeep
step before every writing command (`upkeep.prepare`).

An agent with its own identity is a sub-principal of its user in every log of the user. A log can lack it: the user
was admitted by somebody else (`admit`), accepted an invitation in a browser, or founded an organization there. For
every organization of `GET /v1/me` whose verified log has the user as an active member and has no active agent of the
user, the tool appends `agent_add{by: itself}` with its certificate and generation (signed with its own key, L5). The
agent holds no key of that organization yet: the keys follow by catch-up from their holders; the batch wraps only
what the agent already holds (`agent_history`, the keys it learned). A log in which another active agent of the user
is, is left alone - unless that agent is only **superseded** (`replaceable`: a lower generation than this agent's, never
removed by its owner in a verified log, and not revoked at the hub for another reason than `replaced`, `GET
/v1/me/agents`, read only when such an agent exists): this agent's `agent_add` then replaces it, so the user's
membership there stays anchored (ADR-082 section 9.1 as amended); a removal (`revoke.cleanup`, which leaves such an
agent to this step) would count as a revocation and end the consent of an org that agent joined. A refusal (for
example a generation that log does not allow any more) is reported per org.
"""

from __future__ import annotations

from typing import Any, cast

from agent_platform.account import OWN, Account
from agent_platform.batch import build_batch
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_platform.hub import segment
from agent_platform.membership import platform_for
from agent_platform.orgs import crypto_refusal, now_text, require_head, with_retry
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import removed_by_owner

REPLACED = "replaced"


def _ended(account: Account) -> set[str]:
    """Agents the hub revoked for another reason than a replacement (a revocation, an ended session) or let expire."""
    rows = rows_of(account.call("GET", "/v1/me/agents"), "agents")
    return {
        str(row["agent_id"])
        for row in rows
        if isinstance(row.get("agent_id"), str)
        and (row.get("state") == "expired" or (row.get("state") == "revoked" and row.get("revoked_reason") != REPLACED))
    }


def replaceable(account: Account, logs: list[VerifiedLog]) -> frozenset[str]:
    """The user's active agents in `logs` that this agent replaces instead of removing them (module docstring)."""
    gen = account.state.get("gen")
    if account.mode != OWN or not isinstance(gen, int):
        return frozenset()
    states = [log.state for log in logs]
    revoked = removed_by_owner(states)
    found = {
        p.id
        for state in states
        for p in state.principals.values()
        if p.parent == account.user_id and p.active and p.id != account.agent_id and cast(int, p.gen) < gen
    } - revoked
    return frozenset(found - _ended(account)) if found else frozenset()


def can_add(account: Account, log: VerifiedLog) -> bool:
    """This agent may be added to the log: unknown there, or removed only together with its user (ADR-082 section
    9.2; the web's `addable`)."""
    known = log.state.principals.get(account.agent_id)
    return known is None or known.removed_with_user


def missing(account: Account, log: VerifiedLog, replace: frozenset[str] = frozenset()) -> bool:
    """The user is an active member and has no active agent in the log, or only one this agent replaces there."""
    state = log.state
    active = state.agent_of(account.user_id)
    replaced = active is not None and active.id in replace and can_add(account, log)
    return state.member(account.user_id) is not None and (active is None or replaced)


def add(account: Account, org: str, replace: frozenset[str] = frozenset()) -> dict[str, Any] | None:
    """`agent_add{by: itself}` in `org` while it is missing there (or replaces `replace`); None when nothing was
    appended."""
    entry = {
        "type": "agent_add",
        "subject": account.agent_id,
        "user": account.user_id,
        "pub": account.agent.public(),
        "gen": int(account.state["gen"]),
        "cert": account.cert,
    }

    def attempt() -> dict[str, Any] | None:
        log = account.org_log(org)
        if not missing(account, log, replace):
            return None
        try:
            built = build_batch(
                log,
                org=org,
                author=account.agent_id,
                identity=account.agent,
                fields=[entry],
                ts=now_text(),
                held=account.keys(org),
                platform=platform_for(account, log.state, []),
                held_only=True,
                agent_history=True,
            )
        except CryptoError as error:
            raise crypto_refusal(error) from None
        answer = account.call("POST", f"/v1/orgs/{segment(org)}/log", built.body([]))
        require_head(answer, built.log)
        account.remember(org, built.log)
        return {"org_id": org, "seq": built.log.head.seq}

    return with_retry(account, org, attempt)


def add_everywhere(account: Account) -> tuple[list[dict[str, Any]], list[tuple[str, PlatformError]]]:
    """The organizations the agent added itself to, and the refusals per organization (module docstring)."""
    if account.mode != OWN:
        return [], []
    added: list[dict[str, Any]] = []
    failed: list[tuple[str, PlatformError]] = []
    try:
        listed = account.me().get("orgs", [])
    except PlatformError:
        return [], []  # the org list is reported by the other steps; the next run adds
    orgs = [str(item.get("org_id")) if isinstance(item, dict) else "" for item in listed]
    logs = []
    for org in orgs:
        try:
            logs.append(account.org_log(org))
        except (PlatformError, KeyError, TypeError):
            continue  # an org whose log cannot be read now replaces nothing; `add` reports it
    try:
        replace = replaceable(account, logs)
    except PlatformError:
        replace = frozenset()  # nothing is replaced while a log or the hub's list cannot be read; the next run does
    for org in orgs:
        try:
            done = add(account, org, replace)
        except PlatformError as error:
            failed.append((org, error))
            continue
        if done is not None:
            added.append(done)
    return added, failed
