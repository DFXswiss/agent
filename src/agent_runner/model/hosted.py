"""The model access of the user's hosted orchestrator: the subscriptions of every other session (ADR-320 section 1,
change of 2026-12-04).

Owner's words of 2026-12-04, verbatim: "Du schreibst oben irgendwas von Orchestrator und dein privates Abo. Das hat
nichts miteinander zu tun. Also der Orchestrator soll ganz normal laufen, nichts privates Abo."

The hosted orchestrator's task lies in the user's private organization (ADR-320 section 1, ADR-082 section 9.6: its
chat is sealed for that organization only). The platform's pool of subscriptions (`model.operator`) serves the
organizations the verified platform log grants it - never a private one - so until now the walk of `model.access`
left the orchestrator only the owner's own subscription, and it waited whenever that was used up (task 01a23640: paused
for model quota from 2026-12-02 on). Now the walk takes, for such a session, the pool **of an organization of its
owner** instead:

- `pool_org(env, desired)` names that organization for a **main session** (depth 0) whose effective rights profile is
  the built-in `orchestrator` (by the name the hub sends, `profiles.state.effective`; ADR-912 section 3) in **the
  private organization of its
  owner** in the verified log (`orgs.book.private_refusal`: private, the owner its only active user member - the test of
  the main orchestrator's keys, ADR-082 section 9.6): the first organization (by ID) of the verified logs this device
  acts in where the owner is an active user member (`orgs.book.user_member`) and that the pool serves
  (`operator.Pool.serves`: the platform log's grant, or the environment list). None otherwise - every other session,
  a device without a pool or an owner who belongs to no such organization - and the walk is the one of every session.
- With a pool organization the walk (`model.access.walk`) leaves out the owner's own subscription and API key and the
  `platform` step (that budget is the private organization's) and takes the pool's step for the pool organization: the
  most room first, a wait on the earliest release when every entry is used up - the pool's own rules, the same as for
  every session of that organization (`model.fallback`; the pause rules of task 01a2421b apply as to them).
- **Billing** stays the task's (KOR-31, ADR-320 section 1): usage is booked on the private organization and its credit
  rules hold the session as before (`billing.pause.charged`: every session of a platform device); the pool
  organization's grant decides only which subscriptions may serve the owner, as for the owner's sessions there.

**What the hub decides** (00-overview.md B2, stated): which session is the hosted orchestrator comes from the profile
the hub lists - no verified record of this device marks the task. Everything else comes from this device's verified
logs: the private organization with the owner as its only user, the owner's membership in the pool organization and
the pool's grant. So a hub that marks another main session of that private organization as `orchestrator` moves only
a session **of a member of the pool organization**, whose own sessions there the pool serves anyway, and that session
then runs with the profile the hub sends under that name. The runner takes the name as the hub's decision and keeps
no list of types of its own (ADR-912 section 3, E-71); the hub decides profiles for every session anyway, and the
guest still withholds the writing file tools of that name and the relay its writes.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.model import operator
from agent_runner.orgs.book import ATTRIBUTE as BOOK
from agent_runner.orgs.book import OrgBook, book_for, private_refusal, user_member
from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import state as profiles
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.records import LocalSession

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
    holds no list of types of its own (ADR-912 section 3, E-71): the test of this module and of the Telegram bridge
    (`telegram.bridge.hosted`)."""
    profile = await profiles.effective(conn, session_id, parent_id)
    return profile is not None and profile.name == ORCHESTRATOR


async def _orchestrator(context: Any, session_id: str, parent_id: str | None) -> bool:
    """`orchestrator_profile` on a connection of its own."""
    async with store_session(context.pool) as conn:
        return await orchestrator_profile(conn, session_id, parent_id)


async def pool_org_of(
    context: Any, *, session_id: str, parent_id: str | None, depth: int, org_id: str, owner_id: str | None
) -> str | None:
    """The organization whose pool serves the hosted orchestrator's main session (module docstring), else None."""
    if depth != 0 or owner_id is None or context is None:
        return None
    book = _book(context)
    if book is None:
        return None
    pool = await operator.refreshed(context)
    if pool is None or not await _orchestrator(context, session_id, parent_id):
        return None
    if private_refusal(book, org_id, owner_id) is not None:
        return None
    for org in book.acting_orgs():
        if org != org_id and user_member(book, org, owner_id) and pool.serves(org):
            return org
    return None


async def pool_org(env: Any, desired: Desired) -> str | None:
    """`pool_org_of` for a session of the desired state (the walk of `model.access`)."""
    return await pool_org_of(
        env.context,
        session_id=desired.session_id,
        parent_id=desired.parent_session_id,
        depth=desired.depth,
        org_id=desired.org_id,
        owner_id=desired.owner_id,
    )


async def org_for(context: Any, session: LocalSession) -> str:
    """The organization a local session's pool entries are judged for: the pool organization of the hosted
    orchestrator, else the session's own (the renewal in `model.gateways` and the used-up check of `model.fallback`
    follow the walk, so a bound orchestrator is never taken off the pool as "not served")."""
    if context is None or _book(context) is None:
        return session.org_id  # nothing is proven without a book of verified logs
    found = await pool_org_of(
        context,
        session_id=session.id,
        parent_id=session.parent_id,
        depth=session.depth,
        org_id=session.org_id,
        owner_id=session.owner_id,
    )
    return session.org_id if found is None else found
