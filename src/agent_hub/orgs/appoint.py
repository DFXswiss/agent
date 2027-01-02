"""The entries that make an admin of an organization (ADR-1528 section 3).

An `invite` or an `admit` with the role `admin`, and a `role` change to it. The person makes one, and the person's agent
with full access like the person (ADR-5003); an agent that acts as a session makes none (`orgs.routes.person_steps`, on
the log route and the invitation route alike), whatever else the organization holds.
"""

from __future__ import annotations

from agent_hub.log.state import ADMIN

APPOINTING = ("invite", "admit", "role")
"""The entry types whose `role` may make their subject an admin."""


def appoints(body: object) -> bool:
    """Whether an entry's body, as posted, makes an admin or invites one."""
    return isinstance(body, dict) and body.get("type") in APPOINTING and body.get("role") == ADMIN
