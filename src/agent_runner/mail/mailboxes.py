"""The mailboxes a session may read (ADR-099 sections 2 and 3).

`released(context, session)` asks the hub for the mailbox records released to the session's workgroup (`GET
/v1/device/mailboxes?wg_id=`, the hub's plaintext mirror) and keeps a record only when

- it verifies (header names its owner and the kind `mailbox`, the author's signature, `credentials.cache`) and opens
  under the owner's `CK` this device holds;
- its **sealed** release `use.wgs` names the session's workgroup (the mirror only finds candidates: a hub that names
  more allows nothing);
- its owner has explicit `read` or `write` access to that workgroup on the verified membership log now (an owner who
  left the workgroup or the organization ends the release at once);
- its version is not older than the newest this device verified of it (`runner.mailbox_seen`, kept per record): a
  hub that serves an older version that still released the workgroup is refused (no rollback).

A record that fails any of these is left out silently (it is not this session's mailbox); a hub that cannot be reached
fails the operation `hub_unreachable` (retryable). `choose(found, wanted)` picks the mailbox by its ID or its name
(`not_found` naming the released ones, E-05; two released mailboxes of one name are `not_found` naming their IDs,
so the hub's order never decides). The opened body lives only in the returned `Mailbox` for the operation and is
never logged. A mailbox with the provider's own sign-in (`oauth` in place of `imap_password`, ADR-904 stage S2c)
carries its opened body and record version as `grant`, for `oauth.access`. A body with `smtp_host` and `smtp_port`
gives the mailbox its SMTP server (`smtp`, ADR-904 stage S2a; with `smtp_saves_sent`), else it has none; the writing
operations of stage S2a refuse a mailbox with a `grant` (`executors.PROVIDER_SIGN_IN`).

`use(context, session, mailbox, operation_id)` asks the hub whether a writing operation (`mail.draft`, `mail.send`,
`mail.label`, ADR-904 stage S2a) may act on the mailbox now (`POST /v1/device/mailboxes/{id}/write-use`, rule E-76;
the hub's rules are `agent_hub.mailboxes.writing`): None - act now; a number - the hub holds this `mail.send` for
the owner's confirmation (`held_until`) and names after how many seconds to ask again (`retry_after_seconds`, the
hub's schedule, rule E-76). An answer that names no decision, or holds without a valid `retry_after_seconds`, fails
`upstream_error` with `decision_missing` and nothing is done - the device never falls back on a schedule of its own. Its
refusals reach the session in plain words (E-05): `403` with a reason (`REASONS`) or without one (`CENTRAL`) ->
`rights_denied`; `404` -> `not_found`; a hub that cannot be reached, `429` or `5xx` ->
`hub_unreachable` (retryable); any other refusal -> `upstream_error`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_runner.credentials import acting, cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.mail.reader import Server
from agent_runner.mail.writer import Smtp
from agent_runner.operations.extensions import OperationFailed
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as session_of
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "mailbox"
LIST_TARGET = "/v1/device/mailboxes"
REMEDY = "Its owner releases a mailbox in the settings under Mailboxes or with agent-platform mailbox release."


@dataclass(frozen=True)
class Mailbox:
    id: str
    owner_id: str
    name: str | None
    email: str
    server: Server = field(repr=False)
    grant: Grant | None = field(default=None, repr=False)
    """The provider's own sign-in (ADR-904 stage S2c): the body as opened and the record version it was opened from,
    for `oauth.access`; None for a mailbox with an IMAP password."""
    smtp: Smtp | None = field(default=None, repr=False)
    """The SMTP server of `mail.send` (ADR-904 stage S2a); None without one."""


@dataclass(frozen=True)
class Grant:
    """What `oauth.access` needs of a mailbox with the provider's own sign-in: the opened body (it seals the next
    version from it when the provider rotates the refresh token) and the version of the record it came from."""

    body: dict[str, Any] = field(repr=False)
    version: int


def _mailbox(record_id: str, owner: str, body: dict[str, Any], wg_id: str, version: int) -> Mailbox | None:
    if not acting.released(body, wg_id):
        return None
    oauth = body.get("oauth")
    try:
        server = Server(
            host=str(body["imap_host"]),
            port=int(body["imap_port"]),
            user=str(body["imap_user"]),
            password="" if isinstance(oauth, dict) else str(body["imap_password"]),
        )
        email = str(body["email"])
        smtp = _smtp(body)
    except (KeyError, TypeError, ValueError):
        return None
    name = body.get("name")
    grant = Grant(dict(body), version) if isinstance(oauth, dict) else None
    shown = name if isinstance(name, str) else None
    return Mailbox(record_id, owner, shown, email, server, grant=grant, smtp=smtp)


def _smtp(body: dict[str, Any]) -> Smtp | None:
    """The SMTP server of a mailbox body (module docstring)."""
    if "smtp_host" not in body or "smtp_port" not in body:
        return None
    return Smtp(str(body["smtp_host"]), int(body["smtp_port"]), body.get("smtp_saves_sent") is True)


async def released(context: Any, session: LocalSession) -> list[Mailbox]:
    """The mailboxes this session may read (module docstring), newest change first."""
    try:
        answer = await cache._sync(context).client.request("GET", f"{LIST_TARGET}?wg_id={session.wg_id}")
    except (HubRefusal, HubTransportError):
        raise OperationFailed(
            "hub_unreachable", retryable=True, message="The platform could not list the mailboxes; try again."
        ) from None
    log = book_for(context).log(session.org_id)
    items = answer.get("mailboxes") if isinstance(answer, dict) else None
    found: list[Mailbox] = []
    for item in items if isinstance(items, list) else []:
        record_id, owner = (item.get("id"), item.get("owner_id")) if isinstance(item, dict) else (None, None)
        if not isinstance(record_id, str) or not isinstance(owner, str) or log is None:
            continue
        if log.state.explicit_access(owner, session.wg_id) is None:
            continue
        try:
            body = await cache._open(context, owner, KIND, item.get("record"))
        except CredentialUnavailable:
            continue
        header = item["record"]["header"]
        version = int(header["version"])
        current = header.get("id") == record_id and await _newest(context, record_id, owner, version)
        mailbox = _mailbox(record_id, owner, body, session.wg_id, version) if current else None
        body.clear()
        if mailbox is not None:
            found.append(mailbox)
    return found


SEEN = (
    "INSERT INTO runner.mailbox_seen (id, owner_id, version) VALUES (%s, %s, %s)"
    " ON CONFLICT (id) DO UPDATE SET version = GREATEST(runner.mailbox_seen.version, EXCLUDED.version)"
    " RETURNING version"
)


async def _newest(context: Any, record_id: str, owner: str, version: int) -> bool:
    """Record `version` as seen; False when this device verified a newer version of the record before."""
    async with session_of(context.pool) as conn, conn.transaction():
        cursor = await conn.execute(SEEN, (record_id, owner, version))
        row = await cursor.fetchone()
    return row is not None and int(row[0]) == version


def choose(found: list[Mailbox], wanted: str) -> Mailbox:
    """The released mailbox with the ID or name `wanted` (module docstring)."""
    matching = [mailbox for mailbox in found if wanted in (mailbox.id, mailbox.name)]
    if len(matching) == 1:
        return matching[0]
    if matching:
        ids = ", ".join(sorted(mailbox.id for mailbox in matching))
        raise OperationFailed(
            "not_found", message=f"Several mailboxes named {wanted} are released here; name one by its ID: {ids}."
        )
    names = sorted({mailbox.name or mailbox.id for mailbox in found})
    here = f" Released here: {', '.join(names)}." if names else " No mailbox is released here."
    raise OperationFailed(
        "not_found", message=f"No mailbox named {wanted} is released to this workgroup.{here} {REMEDY}"[:1024]
    )


USE_TARGET = "/v1/device/mailboxes/{id}/write-use"
REASONS = {
    "workgroup": f"The mailbox is not released to this workgroup any more; nothing was done. {REMEDY}",
    "owner": (
        "This mailbox is personal: it writes only for its owner's own tasks in a workgroup of the owner's private"
        " organization in which the owner alone writes (ADR-904 decision 13); nothing was done. Its owner marks a"
        " business mailbox with agent-platform mailbox write --business."
    ),
    "declined": "The mailbox's owner declined this message; nothing was sent.",
    "unconfirmed": "The mailbox's owner did not confirm this message in time; nothing was sent. Request it again.",
}
"""The hub's refusals of a writing use (`agent_hub.mailboxes.writing.REASONS`), each with its remedy (E-05)."""
CENTRAL = (
    "This device may not write to mailboxes for this session; nothing was done. For a session on a platform device"
    " only the central executor of the platform does (rule E-62, ADR-538), and none serves this workgroup yet."
)
GONE = "The hub knows no such mailbox or operation for this session any more; nothing was done."
UNREACHABLE = "The platform could not reach the hub for the mailbox; try again."
HUB_REFUSED = "The hub refused the mailbox for this device ({code}); nothing was done."
NO_DECISION = (
    "decision_missing: the hub's answer named no decision on the mailbox, or held the mail without saying when to ask"
    " again (rule E-76); nothing was done."
)
MAX_ASK_AGAIN = 60
"""The longest wait before asking again the contract allows (`retry_after_seconds`); a longer one is no decision."""


def _use_refusal(refused: HubRefusal) -> OperationFailed:
    if refused.status == 429 or refused.status >= 500:
        return OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE)
    if refused.status == 404:
        return OperationFailed("not_found", message=GONE)
    if refused.status == 403:
        reason = refused.detail.get("reason")
        return OperationFailed(
            "rights_denied", message=REASONS.get(reason, CENTRAL) if isinstance(reason, str) else CENTRAL
        )
    return OperationFailed("upstream_error", message=HUB_REFUSED.format(code=refused.code))


def _held(answer: Any) -> int | None:
    """The seconds after which the hub wants to be asked again about a held send, None when the device may act now;
    `upstream_error` (`decision_missing`) for an answer that names no decision or holds without saying when to ask."""
    if not isinstance(answer, dict) or "held_until" not in answer:
        raise OperationFailed("upstream_error", message=NO_DECISION)
    held, again = answer["held_until"], answer.get("retry_after_seconds")
    if held is None:
        return None
    try:
        datetime.strptime(str(held), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        raise OperationFailed("upstream_error", message=NO_DECISION) from None
    if type(again) is not int or not 1 <= again <= MAX_ASK_AGAIN:
        raise OperationFailed("upstream_error", message=NO_DECISION)
    return again


async def use(context: Any, session: LocalSession, mailbox: Mailbox, operation_id: str) -> int | None:
    """The hub's decision on one writing use of the mailbox (module docstring): None - act now; else the seconds the
    hub names before the device asks again."""
    body = {"session_id": session.id, "operation_id": operation_id}
    try:
        answer = await cache._sync(context).client.request("POST", USE_TARGET.format(id=mailbox.id), body)
    except HubTransportError:
        raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
    except HubRefusal as refused:
        raise _use_refusal(refused) from None
    return _held(answer)
