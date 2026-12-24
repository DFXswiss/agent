"""The mapping of a GitHub owner to a platform organization (ADR-2032 S3b; github-request-inventory.md section 4.5).

The readers of the mirror's facts are the members of the platform organization the GitHub owner is mapped to
(decision O-2 is yes, plan section 10). A row of `hub.gh_owner_map` holds that mapping for one owner's login, the key
every row of the mirror is bound by (`agent_hub.ghmirror.store`, "The binding"):

1. an active admin of the organization asks for it (`request`, `PUT /v1/orgs/{org}/github-owners/{owner}`); a second
   request of the same organization is the same request, also one that loses the race for the insert to it, and one
   of another organization while a request or mapping of the owner is open is `409 conflict`; the answer names the
   request's `id`;
2. a platform operator confirms exactly the request it verified, named by its `id` (`confirm`,
   `POST /v1/platform/github-owners/{owner}/confirm`); only a confirmed mapping will grant reads. The organization's
   admin alone cannot prove that the GitHub owner is theirs - the hub holds no fact that says so before package S5
   brings the App's installations from GitHub, and the binding of an `app` hook's installation is an unverified choice
   of the same admins (ADR-2032 S2, Review 1 of #2092) -, so the platform operator, who creates the owner's hooks
   (`POST /v1/platform/github-hooks`), confirms it, as for a hook. A confirmation whose request is no longer the
   owner's open one (ended, and perhaps replaced by another organization's request) is `409 conflict` and confirms
   nothing;
3. an admin of the organization or a platform operator ends it (`end`, `DELETE /v1/orgs/{org}/github-owners/{owner}`);
   the row stays (E-66) and the owner may be asked for again.

One open request or mapping per owner (the partial unique index `gh_owner_map_open`); each step reads the locked open
row by that index (`OPEN`) and writes once (`INSERT`, `CONFIRM`, `END`), audited `github_owner.request`,
`github_owner.confirm` and `github_owner.end` (`agent_hub.audit.chain.append_audit`: the audit lock, the chain's head
and the insert); a request whose insert lost the race reads the winner's row once more (`OPEN`) and writes nothing. A
repeated request or confirmation changes nothing and says so (`agent_hub.audit.recorder.unchanged`).
Nothing reads the mapping yet: the packages that serve the mirror's facts (S7 to S12) take their readers from it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError

OPEN = (
    "SELECT id, org_id, requested_at, confirmed_at FROM hub.gh_owner_map WHERE owner = %s AND ended_at IS NULL"
    " FOR UPDATE"
)
"""The open request or mapping of an owner, by the partial unique index `gh_owner_map_open`, locked for the step."""
INSERT = (
    "INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (owner) WHERE ended_at IS NULL DO NOTHING RETURNING id"
)
"""A new request; nothing when another transaction opened one for the owner in the meantime."""
CONFIRM = "UPDATE hub.gh_owner_map SET confirmed_by = %s, confirmed_at = %s WHERE id = %s AND confirmed_at IS NULL"
END = "UPDATE hub.gh_owner_map SET ended_by = %s, ended_at = %s WHERE id = %s AND ended_at IS NULL"
STATEMENTS = (OPEN, INSERT, CONFIRM, END)
"""Every statement of the mapping; `tests/platform/hub/ghmirror/test_owners_timing.py` times each of them."""


@dataclass(frozen=True)
class OwnerMap:
    """An open request or mapping of an owner."""

    id: UUID
    org_id: UUID
    requested_at: datetime
    confirmed_at: datetime | None

    def answer(self, owner: str) -> dict[str, Any]:
        """The routes' answer (`contracts/api/org-github-owner-put.response.json` and its siblings)."""
        return {
            "id": str(self.id),
            "owner": owner,
            "org_id": str(self.org_id),
            "confirmed": self.confirmed_at is not None,
        }


def _open(connection: Any, owner: str) -> OwnerMap | None:
    found = connection.execute(OPEN, (owner,)).fetchone()
    if found is None:
        return None
    return OwnerMap(UUID(str(found[0])), UUID(str(found[1])), found[2], found[3])


def _audit(connection: Any, action: str, user: UUID, mapping: OwnerMap, *, owner: str, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=mapping.org_id,
            target_kind="gh_owner_map",
            target_id=str(mapping.id),
            detail={"owner": owner, "confirmed": mapping.confirmed_at is not None},
        ),
    )


def request(connection: Any, org: UUID, owner: str, user: UUID, now: datetime) -> dict[str, Any]:
    """Step 1 of the module docstring in the caller's transaction (the caller checked the admin's right)."""
    found = _open(connection, owner)
    if found is None:
        made = UUID(uuid7(int(now.timestamp() * 1000)))
        if connection.execute(INSERT, (made, owner, org, user, now)).fetchone() is not None:
            found = OwnerMap(made, org, now, None)
            _audit(connection, "github_owner.request", user, found, owner=owner, now=now)
            return found.answer(owner)
        # another transaction committed a request of the owner after the first read: under READ COMMITTED this read
        # sees it, locked; an organization's own winner is the same request, without a second audit row
        found = _open(connection, owner)
        if found is None:  # the winner ended before this read: nothing is open, and the caller may ask again
            raise HubError("conflict")
    if found.org_id != org:
        raise HubError("conflict")
    unchanged()  # the organization's own open request or mapping: nothing is written
    return found.answer(owner)


def confirm(connection: Any, owner: str, request_id: UUID, user: UUID, now: datetime) -> dict[str, Any]:
    """Step 2 of the module docstring (the caller checked the operator's right): `404 not_found` without an open
    request, `409 conflict` when the open request is not `request_id`; a confirmed mapping answers as it is."""
    found = _open(connection, owner)
    if found is None:
        raise HubError("not_found")
    if found.id != request_id:
        raise HubError("conflict")
    if found.confirmed_at is None:
        connection.execute(CONFIRM, (user, now, found.id))
        found = OwnerMap(found.id, found.org_id, found.requested_at, now)
        _audit(connection, "github_owner.confirm", user, found, owner=owner, now=now)
    else:
        unchanged()  # confirmed before: nothing is written
    return found.answer(owner)


def end(connection: Any, org: UUID, owner: str, user: UUID, now: datetime) -> dict[str, Any]:
    """Step 3 of the module docstring (the caller checked the admin's or operator's right): `404 not_found` without
    an open request or mapping of the organization."""
    found = _open(connection, owner)
    if found is None or found.org_id != org:
        raise HubError("not_found")
    connection.execute(END, (user, now, found.id))
    _audit(connection, "github_owner.end", user, found, owner=owner, now=now)
    return {**found.answer(owner), "ended": True}
