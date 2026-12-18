"""Two-key release approvals (ADR-1684): a merge into a release base needs two approvals with passkeys.

A person approves exactly one head of one pull request into a release base (`staging`, `main`) with an approval passkey
of ADR-849 section 5 (`hub.approval_passkey`): the passkey's WebAuthn assertion over the SSHSIG signed-data blob of
`message(...)` in the namespace `NAMESPACE`, wrapped as an OpenSSH `webauthn-sk` signature
(`agent_hub.deploy.sshsig.verify_webauthn`). The merge executor of ADR-1660 writes a merge into a release base only
while `REQUIRED` approvals of exactly the request's pinned head count (`VALID`).

An approval counts while, at the time of the check:

- its passkey is not retired and still belongs to the approver;
- the approver holds an open release grant (`hub.merge_grant`: not revoked, not ended) of the workgroup for the
  repository and the base - the grants are the whitelist, there is no other list;
- the approver is an active member of the organization.

Distinct passkeys count, not distinct persons: one person with two passkeys gives two approvals (the owner's rule of
exactly two valid approvals of whitelisted keys, ADR-758 correction). An approval is never changed or deleted (rule
E-66); a new head needs new approvals, and an approval of an older head never counts for a newer one.

- `POST /v1/workgroups/{wg}/release-approvals` (`wg:write`, never a session): `approve`.
- `GET /v1/workgroups/{wg}/release-approvals?repo=&number=` (`wg:read`): `listing`, the text to sign for the current
  head as the hub's reader keeps it, the approvals of that head and how many count.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.ceremonies import credential_reference
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.merging import MERGE_REPOS, grants, is_release, requests
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
NAMESPACE = sshsig.NS_RELEASE
"""The SSHSIG namespace of a release approval: `dfx-release`, never a deploy namespace."""
AUDIT = "workgroup.release_approval"
REQUIRED = 2
"""The approvals of distinct passkeys a merge into a release base needs (the owner's rule: exactly two)."""
SHOWN = 100
"""The newest approvals of one head `listing` answers; `cut` says when older ones were left out."""
_COLUMNS = "id, repo, number, base, head_sha, credential_id, approved_by, created_at"
_COUNTS = (
    "EXISTS (SELECT 1 FROM hub.approval_passkey k WHERE k.credential_id = a.credential_id"
    " AND k.user_id = a.approved_by AND k.retired_at IS NULL)"
    " AND EXISTS (SELECT 1 FROM hub.merge_grant g WHERE g.wg_id = %(wg)s AND g.person_id = a.approved_by"
    " AND g.repo = a.repo AND g.base = a.base AND g.release AND g.revoked_at IS NULL"
    " AND (g.until IS NULL OR g.until > %(now)s))"
    " AND EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = a.org_id AND m.principal_id = a.approved_by"
    " AND m.kind = 'user' AND m.removed_seq IS NULL)"
)
"""An approval `a` counts for a merge of the workgroup `wg` at `now` (module docstring): the grant is the whitelist of
the workgroup whose merge is checked, whichever workgroup the approval was given in."""
VALID = (
    "SELECT count(*) FROM hub.release_approval a WHERE a.org_id = %(org)s AND a.repo = %(repo)s"
    f" AND a.number = %(number)s AND a.head_sha = %(head)s AND a.base = %(base)s AND {_COUNTS}"
)
"""The approvals that count for one head (one row per passkey: `release_approval_once`); one statement, keyed by the
unique index's prefix `org_id, repo, number, head_sha`."""
_LIST = (
    f"SELECT {', '.join('a.' + column for column in _COLUMNS.split(', '))}, a.base = %(base)s AND {_COUNTS}"
    " FROM hub.release_approval a WHERE a.org_id = %(org)s AND a.repo = %(repo)s AND a.number = %(number)s"
    " AND a.head_sha = %(head)s ORDER BY a.created_at DESC, a.id DESC LIMIT %(shown)s"
)
_KEY = "SELECT public_key FROM hub.approval_passkey WHERE credential_id = %s AND user_id = %s AND retired_at IS NULL"


def message(repo: str, number: int, base: str, head_sha: str) -> bytes:
    """The text a release approval signs: the repository in lower case, the number, the base and the head."""
    text = f"dfx-release-approval/v1\nrepo {repo.lower()}\npull {number}\nbase {base}\nhead {head_sha}\n"
    return text.encode("ascii")


def valid(
    connection: Connection, *, org: UUID, wg: UUID, repo: str, number: int, base: str, head: str, now: datetime
) -> int:
    """How many approvals of distinct passkeys count for exactly `head` of the pull request into `base` at `now`."""
    params = {"org": org, "wg": wg, "repo": repo, "number": number, "base": base, "head": head, "now": now}
    row = cast(tuple[int], connection.execute(VALID, params).fetchone())
    return int(row[0])


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    ident, repo, number, base, head, credential, approved_by, created = row[:8]
    return {
        "id": str(ident),
        "repo": repo,
        "number": number,
        "base": base,
        "head_sha": head,
        "credential_id": b64url_encode(bytes(credential)),
        "approved_by": str(approved_by),
        "created_at": format_time(created),
    }


def _pull(connection: Connection, *, org: UUID, wg: UUID, repo: str, number: int) -> requests.Pull:
    found = requests.pull(connection, org=org, wg=wg, repo=repo, number=number)
    if found is None or not found.linked:
        raise HubError("not_found")
    return found


def _name(repo: str) -> str:
    name = repo.lower()
    if name not in MERGE_REPOS:
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    return name


def listing(connection: Connection, user: UUID, wg: UUID, *, repo: str, number: int, now: datetime) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/release-approvals?repo=&number=` (`wg:read`): the pull request as the hub's reader keeps
    it, the namespace and the text an approval of its current head signs, the newest `SHOWN` approvals of that head
    (each with whether it counts now) and how many count (`valid`, as the executor counts them)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    org = cast(UUID, rights.wg_org(connection, wg))
    name = _name(repo)
    found = _pull(connection, org=org, wg=wg, repo=name, number=number)
    keys = {"org": org, "wg": wg, "repo": name, "number": number, "base": found.base, "head": found.head_sha}
    rows = connection.execute(_LIST, {**keys, "now": now, "shown": SHOWN + 1}).fetchall()
    approvals = [{**_view(row), "counts": bool(row[8])} for row in rows[:SHOWN]]
    count = valid(connection, org=org, wg=wg, repo=name, number=number, base=found.base, head=found.head_sha, now=now)
    return {
        "repo": name,
        "number": number,
        "base": found.base,
        "head_sha": found.head_sha,
        "state": found.state,
        "release": is_release(found.base),
        "namespace": NAMESPACE,
        "message": message(name, number, found.base, found.head_sha).decode("ascii"),
        "approvals": approvals,
        "cut": len(rows) > SHOWN,
        "valid": count,
        "required": REQUIRED,
    }


def _checked_pull(connection: Connection, *, org: UUID, wg: UUID, repo: str, number: int, base: str, head: str) -> None:
    """The reader's facts of the pull request are exactly the approved ones, else the refusal of a merge request."""
    found = _pull(connection, org=org, wg=wg, repo=repo, number=number)
    for reason, differs in (
        ("not_open", found.state != "open"),
        ("base_mismatch", found.base != base),
        ("stale_head", found.head_sha != head),
    ):
        if differs:
            raise HubError("conflict", detail={"reason": reason})


def _verified(signature: str, text: bytes, *, point: bytes, rp_id: str, origin: str) -> None:
    """The armored signature is a passkey approval of `text` in `NAMESPACE` by exactly the key `point`."""
    try:
        sshsig.verify_webauthn(
            sshsig.blob_of_armored(signature), text, point=point, application=rp_id, origin=origin, namespace=NAMESPACE
        )
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": ["/signature"]}) from None


def approve(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    base: str,
    head_sha: str,
    credential_id: str,
    signature: str,
    rp_id: str,
    origin: str,
    now: datetime,
    session: bool = False,
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/release-approvals` (`wg:write`, module docstring): the approval and how many approvals
    of the head count now. The same passkey's approval of the same head again changes nothing."""
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    if session:
        raise HubError("mode_needs_instruction")
    org = cast(UUID, rights.wg_org(connection, wg))
    name = _name(repo)
    if not is_release(base):
        raise HubError("request_invalid", detail={"pointers": ["/base"]})
    credential = b64url_decode(credential_id)  # the body's form bounds it to 1023 bytes
    if credential is None:
        raise HubError("request_invalid", detail={"pointers": ["/credential_id"]})
    _checked_pull(connection, org=org, wg=wg, repo=name, number=number, base=base, head=head_sha)
    key = connection.execute(_KEY, (credential, user)).fetchone()
    if key is None:
        raise HubError("forbidden")
    if grants.covering(connection, wg, person=user, repo=name, base=base, now=now) is None:
        raise HubError("forbidden", detail={"reason": "no_grant"})
    _verified(signature, message(name, number, base, head_sha), point=bytes(key[0]), rp_id=rp_id, origin=origin)
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    row = connection.execute(
        "INSERT INTO hub.release_approval (id, org_id, wg_id, repo, number, base, head_sha, credential_id, approved_by,"
        " signature, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        f" ON CONFLICT (org_id, repo, number, head_sha, credential_id) DO NOTHING RETURNING {_COLUMNS}",
        (ident, org, wg, name, number, base, head_sha, credential, user, signature, now),
    ).fetchone()
    if row is None:
        row = connection.execute(
            f"SELECT {_COLUMNS} FROM hub.release_approval WHERE org_id = %s AND repo = %s AND number = %s"
            " AND head_sha = %s AND credential_id = %s",
            (org, name, number, head_sha, credential),
        ).fetchone()
        unchanged()
    else:
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action=AUDIT,
                result="ok",
                org_id=org,
                wg_id=wg,
                target_kind="release_approval",
                target_id=str(row[0]),
                # no repository or branch name in the audit (02-data-model.md section 2.9): the approval's record names
                # them; the passkey by its reference, as `auth.passkey_add` names it
                detail={"passkey_id": credential_reference(credential)},
            ),
        )
    approval = _view(cast(tuple[Any, ...], row))
    count = valid(connection, org=org, wg=wg, repo=name, number=number, base=base, head=head_sha, now=now)
    return {"approval": approval, "valid": count, "required": REQUIRED}
