"""The organizations a session may be served for: its own, and for the user's hosted orchestrator those of its owner
(ADR-320 section 1, change of 2026-12-04; KONZEPT E-73, ADR-818 sections 2, 5 and 10).

Owner's words of 2026-12-04, verbatim: "Du schreibst oben irgendwas von Orchestrator und dein privates Abo. Das hat
nichts miteinander zu tun. Also der Orchestrator soll ganz normal laufen, nichts privates Abo."

The hosted orchestrator's task lies in the user's private organization (ADR-320 section 1, ADR-082 section 9.6: its
chat is sealed for that organization only). The subscriptions of the organizations serve the organizations the
verified platform log grants them - never a private one - so the hosted orchestrator runs on the subscriptions **of
an organization of its owner**. **The hub chooses** that organization and the subscription (ADR-818 section 2: the
rule moved to `agent_hub.models.access` unchanged); this device names no organization and takes none in its place.

What stays here is the runner's own check of such an order (ADR-090 section 3): `served_for(env, desired)` answers
the organizations for which a subscription may serve the session -

- every session: its own organization;
- besides, for **every session of an admin's private organization** while the hub's desired state names the switch
  `admin_private_accesses` on (`subscriptions.admin_private` true, ADR-1907; `private_served`): every organization of
  the verified logs this device acts in where the owner is an active **admin** (`admin_orgs`, the private organization
  as `orgs.book.private_refusal` tests it). With the switch off, or towards an older hub, nothing is added. The central
  relay asks the same function for the sessions it serves (`relay.resolver.ExecutorResolver`);
- besides, for a **main session** (depth 0) whose effective rights profile is the built-in `orchestrator` (by the
  name the hub sends, `profiles.state.effective`; ADR-912 section 4) in **the private organization of its owner** in
  the verified log
  (`orgs.book.private_refusal`: private, the owner its only active user member - the test of the main orchestrator's
  keys, ADR-082 section 9.6): every organization of the verified logs this device acts in where the owner is an
  active user member (`orgs.book.user_member`);
- besides, for every session with an owner: that person's own sessions (`operator.own`, ADR-1882, "Built: the own
  sessions as a use"), for which only a record of that person whose sealed use names the person serves
  (`operator.sealed_allows`) - no organization, and no membership is asked for it.

`model.ordered.entry` and the renewal of `model.gateways` then check the ordered entry against these organizations:
the hub's list must release it for one of them, and the sealed use must allow that one. They test membership; they
never rank or pick among the organizations.

- **Billing** stays the task's (KOR-31, ADR-320 section 1): usage is booked on the private organization and its credit
  rules hold the session as before (`billing.pause.charged`: every session of a platform device). The same holds for a
  session of an admin's private organization (ADR-1907).

**What the hub decides** (00-overview.md B2, stated): which session is the hosted orchestrator comes from the profile
the hub lists - no verified record of this device marks the task. Everything else comes from this device's verified
logs: the private organization with the owner as its only user and the owner's membership in the other organization.
So a hub that marks another main session of that private organization as `orchestrator` moves only a session **of a
member of the organization it is served for**, whose own sessions there are served anyway, and that session then runs
with the profile the hub sends under that name. The runner takes the name as the hub's decision and keeps no list of
types of its own (ADR-912 section 4, E-76); the hub decides the profile of every session anyway, and the guest still
withholds the writing file tools of that name and the relay its writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.model import operator
from agent_runner.orgs.book import ATTRIBUTE as BOOK
from agent_runner.orgs.book import OrgBook, admin_member, book_for, private_refusal, user_member
from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import state as profiles

ADMIN_PRIVATE = "admin_private"
"""The field of the hub's switch `admin_private_accesses` in `subscriptions` of the desired state (ADR-1907)."""
ORCHESTRATOR = "orchestrator"
"""The name of the built-in profile of the hosted orchestrator's task (`agent_hub.profiles.model.ORCHESTRATOR`)."""


def _book(context: Any) -> OrgBook | None:
    """The daemon's book of verified logs (`orgs.book.book_for`); None for a context without identity and without a
    book (no verified log: nothing is proven)."""
    found: OrgBook | None = getattr(context, BOOK, None)
    if found is not None:
        return found
    return None if getattr(context, "identity", None) is None else book_for(context)


async def orchestrator_profile(conn: AsyncConnection[Any], session_id: str, parent_id: str | None) -> bool:
    """The session's effective profile is the built-in `orchestrator` - the name the hub gives only to the tasks it
    created as hosted orchestrators and locks there (ADR-320 section 3); the runner takes the hub's value as it is and
    holds no list of types of its own (ADR-912 section 4, E-76): the test of this module and of the Telegram bridge
    (`telegram.bridge.hosted`)."""
    profile = await profiles.effective(conn, session_id, parent_id)
    return profile is not None and profile.name == ORCHESTRATOR


async def _orchestrator(context: Any, session_id: str, parent_id: str | None) -> bool:
    """`orchestrator_profile` on a connection of its own."""
    async with store_session(context.pool) as conn:
        return await orchestrator_profile(conn, session_id, parent_id)


def admin_private_on(desired: Mapping[str, Any] | None) -> bool:
    """The hub of this desired state has the switch `admin_private_accesses` on (`subscriptions.admin_private`
    true, ADR-1907); an older hub (no field) and any value that is not true count as off."""
    section = None if desired is None else desired.get("subscriptions")
    return isinstance(section, Mapping) and section.get(ADMIN_PRIVATE) is True


def admin_orgs(book: OrgBook, org_id: str, owner_id: str | None) -> frozenset[str]:
    """**The runner's one rule of an admin's private organization** (ADR-1907; the hub's is
    `agent_hub.subscriptions.shared.admin_orgs`): when `org_id` is the private organization of `owner_id` in the
    verified log this device acts in (`orgs.book.private_refusal`: private, the owner its only active user member),
    every other organization of the verified logs this device acts in where the owner is an active admin
    (`orgs.book.admin_member`); else none. From this device's verified logs only - never the hub's word - so a hub
    that named another organization moves no session that is not of such an admin."""
    if owner_id is None or private_refusal(book, org_id, owner_id) is not None:
        return frozenset()
    return frozenset(org for org in book.acting_orgs() if org != org_id and admin_member(book, org, owner_id))


def _desired(context: Any) -> Mapping[str, Any] | None:
    """The newest desired state of the daemon (`model.gateways.running_service`), None without one."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - gateways imports this module

    service = running_service(context)
    return None if service is None else service.env.desired


def private_served(
    context: Any, org_id: str, owner_id: str | None, desired: Mapping[str, Any] | None = None
) -> frozenset[str]:
    """`admin_orgs` while the hub's desired state (`desired`, else the daemon's newest) has the switch on
    (`admin_private_on`), else none: the organizations a session of `org_id` may be served for besides its own, for
    the relay of a central executor (`relay.resolver.ExecutorResolver`) and `served_for`."""
    if context is None or owner_id is None:
        return frozenset()
    if not admin_private_on(desired if desired is not None else _desired(context)):
        return frozenset()
    book = _book(context)
    return frozenset() if book is None else admin_orgs(book, org_id, owner_id)


async def served_for(
    context: Any,
    *,
    session_id: str,
    parent_id: str | None,
    depth: int,
    org_id: str,
    owner_id: str | None,
    desired: Mapping[str, Any] | None = None,
) -> frozenset[str]:
    """What a subscription may serve the session for (module docstring): the own sessions of its owner
    (`operator.own`), and the organizations - its own, for a session of an
    admin's private organization while the hub's switch is on those its owner is an active admin of
    (`private_served`, by `desired` or the daemon's newest desired state), and for the hosted orchestrator's main
    session those its owner is an active user member of."""
    own = frozenset({org_id}) | private_served(context, org_id, owner_id, desired)
    if owner_id is not None:
        own |= {operator.own(owner_id)}
    if depth != 0 or owner_id is None or context is None:
        return own
    book = _book(context)
    if book is None or not await _orchestrator(context, session_id, parent_id):
        return own
    if private_refusal(book, org_id, owner_id) is not None:
        return own
    return own | {org for org in book.acting_orgs() if user_member(book, org, owner_id)}


async def of_desired(env: Any, desired: Any) -> frozenset[str]:
    """`served_for` of a session as its start or resume names it (`sessions.desired.Desired`)."""
    return await served_for(
        env.context,
        session_id=desired.session_id,
        parent_id=desired.parent_session_id,
        depth=desired.depth,
        org_id=desired.org_id,
        owner_id=desired.owner_id,
        desired=getattr(env, "desired", None),
    )


async def of_session(context: Any, session: Any) -> frozenset[str]:
    """`served_for` of a local session (`sessions.records.LocalSession`): the renewal of a bound session."""
    return await served_for(
        context,
        session_id=session.id,
        parent_id=session.parent_id,
        depth=session.depth,
        org_id=session.org_id,
        owner_id=session.owner_id,
    )
