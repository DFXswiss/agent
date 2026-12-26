"""The entries that make an admin of an organization (ADR-1528 section 3).

An `invite` or an `admit` with the role `admin`, and a `role` change to it. An agent paired to a platform session
(`agents.scope.session_paired`) appends one only with the person's step confirmation (`orgs.routes.admin_gate`, on the
log route and the invitation route alike), whatever else the organization holds. The person sees that the request makes
an admin and, for an `admit` and a `role` change, of which account (`shown`); an invitation names no account.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agent_hub.errors import HubError
from agent_hub.log.state import ADMIN
from agent_hub.orgs.append import trust_entry
from agent_hub.stepconfirm.gate import UUID_TEXT

APPOINTING = ("invite", "admit", "role")
"""The entry types whose `role` may make their subject an admin."""
MAKES_ADMIN = "makes_admin"
ACCOUNT = "account"
SHOWN = frozenset({MAKES_ADMIN, ACCOUNT})
"""The fields the person sees of such a request beside those of its body (`stepconfirm.gate.decisive`)."""


def appoints(body: object) -> bool:
    """Whether an entry's body, as posted, makes an admin or invites one."""
    return isinstance(body, dict) and body.get("type") in APPOINTING and body.get("role") == ADMIN


def shown(bodies: Sequence[object]) -> dict[str, Any] | None:
    """What the person sees of the entry of `bodies` that makes an admin; None without one. One confirmation decides
    one admin: a further one in the batch, a `trust` entry beside it (a confirmation of its own) and a subject that is
    no account ID are `400 request_invalid`."""
    found = [index for index, body in enumerate(bodies) if appoints(body)]
    if not found:
        return None
    others = found[1:] + [index for index, body in enumerate(bodies) if trust_entry(body)]
    if others:
        raise HubError("request_invalid", detail={"pointers": [f"/entries/{others[0]}"]})
    body = bodies[found[0]]
    assert isinstance(body, dict)
    if body["type"] == "invite":
        return {MAKES_ADMIN: True}
    subject = body.get("subject")
    if not isinstance(subject, str) or UUID_TEXT.fullmatch(subject) is None:
        raise HubError("request_invalid", detail={"pointers": [f"/entries/{found[0]}"]})
    return {MAKES_ADMIN: True, ACCOUNT: subject}
