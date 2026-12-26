"""Org invitations (03-api.md section 4.2, 04-crypto.md sections 4.6, 4.7 and 5.7, ADR-005).

An admin browser draws a code, appends the `invite` entry and uploads the sealed package in **one** request
(`POST /v1/orgs/{org}/invites {entry, package_ct}`); the hub appends the entry through the log service of the orgs
area (`agent_hub.orgs.append.append_batch`, L1-L8 included) and, in the same transaction, stores the invitation row:
`scope = org`, `kind` and `expires_at` of the entry, `log_seq` = the entry's `seq`, `created_by` = the admin and the
package. Hub rules on top of the log rules: the expiry lies in the future and at most 30 days ahead (03-api.md
section 12; `400 request_invalid` with the pointer of `expires`), the invitation ID is not used by any other
invitation (`409 id_conflict`). Repeating a create with the identical entry (and package) answers the original
`{invite_id, seq}` again; the defaults 72 h (user) and 24 h (device) are chosen by the browser, the hub stores what the
signed entry says.

`invite_revoke` goes through `POST /v1/orgs/{org}/invites/{id}/revoke {entry}`: the entry must name the invitation of
the path; the log rules refuse a used (`invite_consumed`) or revoked (`invite_revoked`) invitation, also one that ended
with its creator's admin right (the `remove` or demotion of the admin that created it, 04-crypto.md section 4.7). The
log projection is the only writer of the row's revocation (`agent_hub.orgs.projection`): every entry that revokes an
unused invitation - this `invite_revoke`, or that `remove` or demotion - sets `revoked_at` to its receipt time and
deletes the package. An identical repeat of a stored revocation answers its `seq` again.

The package is also deleted when the invitation is used (the `accept` of the orgs area) and when it expires (job
`invites.expire_packages`, `agent_hub.invites.jobs`). Admins list the org's invitations newest first with the state
`used` > `revoked` > `expired` > `open` (the precedence of the platform invitations, `agent_hub.platform.invites`)
and the inviter's `status` with `accepted_by` (`status_of`; the web client and the agent tool show it and compute
none of their own): at most `MAX_LISTED`, or page by page with `before`/`limit` (ADR-086 section 2,
`agent_hub.events.paging`), every page with the bounded `total` of the list (`agent_hub.events.totals`). `kind` keeps
the invitations of people or of devices, `state` those that still stand (`STATES`): rows and total alike, so a client
that shows only open invitations names the hub's number of them.
Audit: `invite.create`/`invite.revoke` (metadata only) next to the `log.<type>` rows of the log service.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.agents.notify import account_change
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.config import LIMITS
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.events import paging, totals
from agent_hub.orgs import logs, rights
from agent_hub.orgs.append import Appender, AppendResult, Extra, append_batch
from agent_hub.platform.invites import state_of

Connection = psycopg.Connection[Any]
MAX_LISTED = 1000
EXPIRES_POINTER = "/entry/body/expires"
KINDS = ("user", "device")
_STANDS = " AND i.revoked_at IS NULL AND i.expires_at > %(now)s AND i.created_at > %(since)s"
STATES = {"open": f"{_STANDS} AND i.used_at IS NULL", "current": _STANDS}
"""The values of the query parameter `state` and the condition of each: `open` as the row's `state` (`state_of`: neither
used nor revoked nor expired), `current` also the used ones until their expiry (`status_of`: `accepted`). The creation
time bounds the read: an invitation expires at most `invite_max_seconds` after it was created (module docstring), so
only the range of `invite_org` since then can hold one that stands, however many the organization ever had."""
_STANDS_WITHIN = timedelta(seconds=LIMITS["invite_max_seconds"], days=1)
"""How long after its creation an invitation can stand, with a day to spare."""


@dataclass(frozen=True)
class Stored:
    """The answer of a create or revoke and, unless it was a replay, the committed append."""

    invite_id: str
    seq: int
    result: AppendResult | None


def entry_body(entry: Mapping[str, Any], entry_type: str) -> dict[str, Any]:
    """The body of a submitted entry of `entry_type` (`400 request_invalid` with the pointer `/entry` otherwise)."""
    body = entry.get("body")
    if (
        not isinstance(body, dict)
        or body.get("type") != entry_type
        or not isinstance(body.get("invite_id"), str)
        or type(body.get("seq")) is not int
    ):
        raise HubError("request_invalid", detail={"pointers": ["/entry"]})
    return cast(dict[str, Any], body)


def stored_entry(connection: Connection, org_id: UUID, seq: int) -> dict[str, Any] | None:
    """The stored log entry at `seq`, None when there is none."""
    found = logs.entries(connection, org_id, seq - 1, 1)
    return found[0] if found else None


def lock_org(connection: Connection, org_id: UUID) -> None:
    """Lock the org row before the invitation row: the order of every log append (`accept` locks the org, then the
    invitation), so a revoke or create racing an accept waits instead of deadlocking."""
    logs.org_row(connection, org_id, lock=True)


def _audit(
    connection: Connection, action: str, *, user: UUID, org_id: UUID, invite_id: str, kind: str, now: datetime
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org_id,
            target_kind="invite",
            target_id=invite_id,
            detail={"invite_id": invite_id, "kind": kind},
        ),
    )


def _append(
    connection: Connection,
    *,
    org_id: UUID,
    appender: Appender,
    entry: Mapping[str, Any],
    seq: int,
    now: datetime,
    root_key: bytes,
    extra: Extra,
) -> AppendResult:
    return append_batch(
        connection,
        org_id=org_id,
        appender=appender,
        expected_seq=seq,
        entries=[dict(entry)],
        wraps=[],
        events=[],
        now=now,
        root_key=root_key,
        extra=extra,
    )


def create(
    connection: Connection,
    *,
    org_id: UUID,
    user: UUID,
    entry: Mapping[str, Any],
    package: bytes,
    now: datetime,
    root_key: bytes,
    appender: Appender | None = None,
) -> Stored:
    """Append the `invite` entry and store the invitation with its package (module docstring); `appender` is the
    cryptographic actor of the request (the user's own-identity agent signs the entry `by` itself, ADR-082), by
    default the user."""
    body = entry_body(entry, "invite")
    invite_id = cast(str, body["invite_id"])
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
    lock_org(connection, org_id)
    existing = connection.execute(
        "SELECT org_id, log_seq, package_ct FROM hub.invite WHERE id = %s FOR UPDATE", (invite_id,)
    ).fetchone()
    if existing is not None:
        other_org, log_seq, package_ct = existing
        same_package = package_ct is None or bytes(package_ct) == package
        if other_org == org_id and same_package and stored_entry(connection, org_id, cast(int, log_seq)) == dict(entry):
            unchanged()
            return Stored(invite_id, cast(int, log_seq), None)
        raise HubError("id_conflict")

    def store(connection: Connection, result: AppendResult) -> None:
        expires = parse_time(cast(str, body["expires"]))  # the format was checked by the log rules
        if not now < expires <= now + timedelta(seconds=LIMITS["invite_max_seconds"]):
            raise HubError("request_invalid", detail={"pointers": [EXPIRES_POINTER]})
        try:
            with connection.transaction():
                connection.execute(
                    "INSERT INTO hub.invite (id, scope, kind, org_id, log_seq, created_by, created_at, expires_at,"
                    " package_ct) VALUES (%s, 'org', %s, %s, %s, %s, %s, %s, %s)",
                    (invite_id, body["kind"], org_id, result.head.seq, user, now, expires, package),
                )
        except psycopg.errors.UniqueViolation:  # an invitation with this ID was created meanwhile
            raise HubError("id_conflict") from None
        _audit(connection, "invite.create", user=user, org_id=org_id, invite_id=invite_id, kind=body["kind"], now=now)
        if body.get("role") == "admin":
            # an agent invited an admin: the user is told (KOR-24), live after the commit (`publish_append`)
            result.notices.extend(account_change(connection, user, "invite_created", now, target=org_id))

    result = _append(
        connection,
        org_id=org_id,
        appender=appender or Appender(str(user), "user"),
        entry=entry,
        seq=body["seq"],
        now=now,
        root_key=root_key,
        extra=store,
    )
    return Stored(invite_id, result.head.seq, result)


def revoke(
    connection: Connection,
    *,
    org_id: UUID,
    user: UUID,
    invite_id: str,
    entry: Mapping[str, Any],
    now: datetime,
    root_key: bytes,
    appender: Appender | None = None,
) -> Stored:
    """Append the `invite_revoke` entry, mark the invitation revoked and delete its package (`appender` as for
    `create`)."""
    body = entry_body(entry, "invite_revoke")
    if body["invite_id"] != invite_id:
        raise HubError("request_invalid", detail={"pointers": ["/entry/body/invite_id"]})
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
    lock_org(connection, org_id)
    row = connection.execute(
        "SELECT kind, revoked_at FROM hub.invite WHERE id = %s AND org_id = %s FOR UPDATE", (invite_id, org_id)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    kind, revoked_at = row
    if revoked_at is not None:
        for seq, text in connection.execute(
            "SELECT seq, entry_text FROM hub.membership_entry WHERE org_id = %s AND type = 'invite_revoke'"
            " ORDER BY seq",
            (org_id,),
        ).fetchall():
            if json.loads(text) == dict(entry):
                unchanged()
                return Stored(invite_id, seq, None)

    def store(connection: Connection, _result: AppendResult) -> None:
        # the log projection of the entry has marked the row revoked and deleted its package (module docstring)
        _audit(connection, "invite.revoke", user=user, org_id=org_id, invite_id=invite_id, kind=kind, now=now)

    result = _append(
        connection,
        org_id=org_id,
        appender=appender or Appender(str(user), "user"),
        entry=entry,
        seq=body["seq"],
        now=now,
        root_key=root_key,
        extra=store,
    )
    return Stored(invite_id, result.head.seq, result)


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _opened(connection: Connection, org_id: UUID, invite_ids: list[str]) -> dict[str, datetime]:
    """The first answered lookup of each invitation (`invite.lookup` audit rows, KOR-36).

    The hub answers and audits every lookup anyway, so the time reveals nothing new (the trust boundary is unchanged).
    """
    rows = connection.execute(
        "SELECT target_id, min(at) FROM hub.audit WHERE org_id = %s AND action = 'invite.lookup'"
        " AND target_kind = 'invite' AND target_id = ANY(%s) GROUP BY target_id",
        (org_id, invite_ids),
    ).fetchall()
    return {str(target): cast(datetime, at) for target, at in rows}


def status_of(
    *,
    used_at: datetime | None,
    used_by: str | None,
    revoked_at: datetime | None,
    expires_at: datetime,
    registered: bool,
    member: str | None,
    opened_at: datetime | None,
    now: datetime,
) -> tuple[str, str | None]:
    """Where an org invitation stands for its inviter (KOR-36, ADR-073) and the member who joined with it.

    The status, in this order of precedence: `revoked`; `expired` (also an accepted one once its expiry passed: the
    inviter's list keeps an accepted invitation only until then); `accepted` (used by an `accept`; `accepted_by` = the
    principal it admitted); `settled` (the account that registered with it is an active member now, admitted
    directly, so it is no longer needed; `accepted_by` = that account); `registered` (an account was registered with
    it, the join is missing); `opened` (its link was looked up); `open`. `member` is the registered account when it is
    an active member of the org, else None. `accepted_by` is None for every other status."""
    if revoked_at is not None:
        return "revoked", None
    if expires_at <= now:
        return "expired", None
    if used_at is not None:
        return "accepted", used_by
    if member is not None:
        return "settled", member
    if registered:
        return "registered", None
    return ("opened" if opened_at is not None else "open"), None


@dataclass(frozen=True)
class Filter:
    """The filters of the list: a kind and a state of `STATES`, each None for every invitation."""

    kind: str | None = None
    state: str | None = None

    def __post_init__(self) -> None:
        if self.kind is not None and self.kind not in KINDS:
            raise HubError("request_invalid", detail={"pointers": ["/kind"]})
        if self.state is not None and self.state not in STATES:
            raise HubError("request_invalid", detail={"pointers": ["/state"]})

    def sql(self) -> str:
        """The conditions on `hub.invite i`; they take `kind`, `now` and `since`."""
        kind = "" if self.kind is None else " AND i.kind = %(kind)s"
        return kind + ("" if self.state is None else STATES[self.state])


EVERY = Filter()


def listing(
    connection: Connection,
    *,
    org_id: UUID,
    user: UUID,
    now: datetime,
    window: paging.Window,
    only: Filter = EVERY,
) -> dict[str, Any]:
    """The org's invitations, newest first (`created_at DESC, id DESC`): at most `MAX_LISTED` (`truncated: true` when
    cut), or one page of `window` with `next_before` (`agent_hub.events.paging`); with the time of the first lookup
    (`opened_at`), the account that registered with the invitation once it is an active member of the org
    (`registered_user`, ADR-073: an invitation of a person admitted directly is settled by the admitting client; no
    other account is named) and the inviter's `status` with `accepted_by` (`status_of`, the one computation of it:
    the web client and the agent tool show it). `only` filters the rows and the `total` of a page alike."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id)
    listed = f"i.org_id = %(org)s{only.sql()}"
    params: dict[str, Any] = {"org": org_id, "kind": only.kind, "now": now, "since": now - _STANDS_WITHIN}
    keyset = ""
    if window.before is not None:
        # the invitation ID is text: it ties in byte order, whatever the database's collation
        keyset = ' AND (i.created_at, i.id COLLATE "C") < (%(at)s, %(id)s)'
        params["at"], params["id"] = window.before
    page = totals.read(
        connection,
        window,
        params,
        count=f"SELECT 1 FROM hub.invite i WHERE {listed}",
        rows="SELECT i.id, i.kind, i.log_seq, i.created_by, i.created_at, i.expires_at, i.registered_user, i.used_at,"
        " i.used_by, i.revoked_at, EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = i.org_id"
        " AND m.principal_id = i.registered_user AND m.removed_seq IS NULL) AS member"
        f' FROM hub.invite i WHERE {listed}{keyset} ORDER BY i.created_at DESC, i.id COLLATE "C" DESC LIMIT %(limit)s',
        columns="id, kind, log_seq, created_by, created_at, expires_at, registered_user, used_at, used_by, revoked_at,"
        " member",
        order='r.created_at DESC, r.id COLLATE "C" DESC',
    )
    rows, more = page.rows, page.more
    opened = _opened(connection, org_id, [str(row[0]) for row in rows])
    invites = []
    for (
        invite_id,
        kind,
        log_seq,
        created_by,
        created_at,
        expires_at,
        registered_user,
        used_at,
        used_by,
        revoked_at,
        member,
    ) in rows:
        # only an account that is a member now (the settled case): the list names no other account
        named = str(registered_user) if member else None
        used = None if used_by is None else str(used_by)
        status, accepted_by = status_of(
            used_at=used_at,
            used_by=used,
            revoked_at=revoked_at,
            expires_at=expires_at,
            registered=registered_user is not None,
            member=named,
            opened_at=opened.get(invite_id),
            now=now,
        )
        invites.append(
            {
                "invite_id": invite_id,
                "kind": kind,
                "state": state_of(used_at, revoked_at, expires_at, now),
                "status": status,
                "accepted_by": accepted_by,
                "log_seq": log_seq,
                "created_by": str(created_by),
                "created_at": format_time(created_at),
                "expires_at": format_time(expires_at),
                "registered": registered_user is not None,
                "registered_user": named,
                "opened_at": _time(opened.get(invite_id)),
                "used_at": _time(used_at),
                "used_by": used,
                "revoked_at": _time(revoked_at),
            }
        )
    return {"invites": invites, **window.extra((rows[-1][4], rows[-1][0]) if more else None), **page.fields}
